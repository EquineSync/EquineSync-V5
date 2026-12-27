#!/usr/bin/env python3
"""Read-only totals before IDENTITY_FEATURES=guardian_terms goes on (#1587 PR 4; the lead, comment 7797977793).

A 13-to-17 login with no guardian who counts is left as it is: not asked, not held, and no guardian is asked for it.
This prints four totals, so the lead can tell whether a list of such logins is needed:
- ``logins_13_to_17``: accounts not deleted whose recorded age is 13 to 17, read as core.terms_prompt.recorded_age
  reads it: the account's own date of birth (when it reads as a date), else its own band; and when neither is known,
  the profile behind the login (core.account_lifecycle.find_linked_minor_profile), read the same way.
- ``without_a_guardian_who_counts``: those of them with no guardian who counts under point 2 for any profile behind
  the login (a profile whose linked_user_id is the login, or the login's student_profile_id). A guardian counts by
  core.minor_safety.guardian_counts_for_login, the link checks that let staff issue the login.
- ``logins_under_13`` and ``under_13_without_a_guardian_who_counts``: the same two for logins whose recorded age is
  under 13, which the reminder lists too (the lead, #2102 review). Kept apart from the 13-to-17 pair.
It prints no ids, names, emails or dates, writes nothing and has no apply step.

FOUNDER-RUN ONLY, with the read-only connection kept outside the repository: never put it on a command line. It imports
no app code and runs under ``python -I``, so it restates the two rules above;
backend/tests/test_teen_logins_without_guardian.py fails if either drifts from the app's.
"""
from __future__ import annotations

import json
import os
import sys
import warnings
from datetime import date, datetime, timezone

ADULT, TEEN, UNDER_13, UNKNOWN = "adult", "minor_13_to_17", "under_13", "unknown"
BANDS = {ADULT, TEEN, UNDER_13, UNKNOWN}
SCOPE, WORKFLOW = "ACCOUNT_CREATION", "account_creation"
AGE_FIELDS = {"_id": 0, "id": 1, "email": 1, "birthdate": 1, "minor_status": 1, "student_profile_id": 1}


# ------------------------------------------------------------------ the age rule (core.minor_safety, core.terms_prompt)

def _born(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _from_birthdate(value, today):
    born = _born(value)
    if not born or born > today:
        return UNKNOWN
    years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    return UNDER_13 if years < 13 else TEEN if years < 18 else ADULT


def _band(value):
    if not isinstance(value, str):
        return UNKNOWN
    band = value.strip().lower()
    return band if band in BANDS else UNKNOWN


def _age_of(record, today):
    from_date = _from_birthdate(record.get("birthdate"), today)
    return from_date if from_date != UNKNOWN else _band(record.get("minor_status"))


def age(user, profile, today):
    """The recorded age: the account's own, else that of ``profile``, the profile found behind the login."""
    own = _age_of(user, today)
    if own != UNKNOWN:
        return own
    return _age_of(profile, today) if profile else UNKNOWN


def _linked_profile(db, user):
    clauses = []
    if user.get("id"):
        clauses += [{"linked_user_id": user["id"]}, {"user_id": user["id"]}]
    email = (user.get("email") or "").strip().lower() if isinstance(user.get("email"), str) else ""
    if email:
        clauses.append({"email": email})
    if not clauses:
        return None
    for collection in ("student_profiles", "riders"):
        doc = db[collection].find_one({"$or": clauses}, {"_id": 0, "birthdate": 1, "minor_status": 1})
        if doc and (doc.get("birthdate") or doc.get("minor_status")):
            return doc
    return None


# ------------------------------------------------------------------ the link rule (core.minor_safety)

def _instant(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        raw = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            try:
                day = date.fromisoformat(raw[:10])
            except ValueError:
                return None
            return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _scopes(values):
    if values is None:
        return set()
    if isinstance(values, str):
        values = [part.strip() for part in values.replace(",", " ").split()]
    return {str(value).strip().upper() for value in values or [] if str(value).strip()}


def _ids(values):
    return [str(value).strip() for value in values or [] if value is not None and str(value).strip()]


def _barn_proven(link, student):
    barn = str(student.get("barn_id") or "").strip()
    if not barn:
        return False
    if link.get("barn_id"):
        return str(link.get("barn_id")).strip() == barn
    verified = {str(link.get(field) or "").strip() for field in ("migration_verified_barn_id", "legacy_barn_id")
                if str(link.get(field) or "").strip()}
    if verified:
        return verified == {barn}
    return bool(link.get("barn_scope_verified") or link.get("legacy_barn_scope_verified"))


def counts(link, student, now):
    """Whether this link's guardian counts for this student: the link checks that let staff issue the login."""
    try:
        expiry = link.get("expires_at")
        if expiry not in (None, "") and _instant(expiry) is None:
            return False
        if not _barn_proven(link, student):
            return False
        if (link.get("status") or "").strip().lower() != "active":
            return False
        ends = _instant(expiry)
        if ends and ends < now:
            return False
        if link.get("suspended_at") or bool(link.get("suspended")) or bool(link.get("disputed")):
            return False
        if SCOPE in _scopes(link.get("restricted_scopes")) or \
                WORKFLOW in {w.lower() for w in _ids(link.get("restricted_workflows"))}:
            return False
        return SCOPE in _scopes(link.get("authority_scopes")) and bool(link.get("guardian_user_id"))
    except (TypeError, ValueError, AttributeError):
        return False


# ------------------------------------------------------------------ the totals

def _has_guardian_who_counts(db, user, now):
    clauses = [{"linked_user_id": user["id"]}] if user.get("id") else []
    if user.get("student_profile_id"):
        clauses.append({"id": user["student_profile_id"]})
    for profile in db.student_profiles.find({"$or": clauses}, {"_id": 0, "id": 1, "barn_id": 1}) if clauses else []:
        for link in db.guardian_links.find({"student_profile_id": profile.get("id")}, {"_id": 0}).limit(100):
            if counts(link, profile, now):
                return True
    return False


def count(db, today=None, now=None):
    now = now or datetime.now(timezone.utc)
    today = today or now.date()
    logins = {TEEN: 0, UNDER_13: 0}
    without = {TEEN: 0, UNDER_13: 0}
    for user in db.users.find({"account_status": {"$ne": "deleted"}}, AGE_FIELDS):
        profile = _linked_profile(db, user) if _age_of(user, today) == UNKNOWN else None
        band = age(user, profile, today)
        if band not in logins:
            continue
        logins[band] += 1
        if not _has_guardian_who_counts(db, user, now):
            without[band] += 1
    return {"logins_13_to_17": logins[TEEN], "without_a_guardian_who_counts": without[TEEN],
            "logins_under_13": logins[UNDER_13], "under_13_without_a_guardian_who_counts": without[UNDER_13]}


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
