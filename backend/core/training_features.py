"""Per-environment switches for Training group features, and the billing notice Training built (``zone_notice``).

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each Training
feature is named in ``TRAINING_FEATURES``, a comma-separated list set per
Render service. Unset means every Training feature is off, which is the
production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "TRAINING_FEATURES"
EVENTS = "events"
PRACTICE = "practice"  # FF-16 rider practice checklists, self-reports, responses
PRACTICE_MEDIA = "practice_media"  # exact-file private review, also requires practice
LESSONS = "lessons"  # FF-15 lesson scheduling additions
# FF-15-R003: group opening definitions only so far; needs lessons too. Keep off until every round is verified.
GROUP_LESSONS = "group_lessons"
RESULTS = "results"  # FF-17-R011 actual results; needs ``events`` too
RIDER_PROGRAMS = "rider_programs"  # FF-16-R001; also requires practice
PROGRAMS = "programs"  # FF-13 training programs and enrollment
CONTRACT_PARTIES = "contract_parties"  # FF-14-R001-a: agreements naming multiple riders
AGREEMENT_CHANGES = "agreement_changes"  # FF-14-R008-a: withdraw an unanswered trainer amendment
PACKAGES = "packages"  # FF-14 lesson packages; expiring credits also need ``credit_expiry``
# FF-14-R006 (lead, 16 Nov 2026): lesson credits expire only while this is on (core/package_terms.in_force), and then
# for every purchase whose terms say they expire (founder, 16 Nov: "All expiring purchases"); needs ``packages`` too.
# Off until Finance's refund-due confirmation exists.
CREDIT_EXPIRY = "credit_expiry"
ASSESSMENTS = "assessments"  # FF-16-R008 rider assessment rubric
LESSON_NOTICES = "lesson_notices"  # FF-15-R010 slice 5: in-app lesson notices (C52)
LESSON_HORSE_CHOICE = "lesson_horse_choice"  # FF-15-R004: Select a lesson horse (QR-115/117); needs ``lessons`` too
ZONE_NOTICE = "zone_notice"  # the monthly pass tells a barn's managers it has no time zone; reaches real managers
CLIENT_CANCEL = "client_cancel"  # FF-15-R008: a rider or guardian cancels a lesson; needs ``lessons`` and ``lesson_notices``
# FF-15-R008 series scope (lead, 17 Nov 2026): a family asks to move a lesson to one of its trainer's open times
# (core/lesson_move_requests); needs ``client_cancel`` too.
LESSON_SERIES_SCOPE = "lesson_series_scope"
# Founder item 11a (8 Nov 2026): only the horse's owner or its current trainer ends or hands over an enrollment;
# needs ``programs`` too.
ENROLLMENT_HANDOVER = "enrollment_handover"
# Training plan PR B (8 Nov 2026): a temporary specialty or clinic trainer on a horse, marking the sessions they log
# (core/training_secondary_grants); needs ``programs`` too.
SECONDARY_TRAINERS = "secondary_trainers"
# Founder item 19d (11 Nov 2026): a trainer logs sessions only on horses they're named on, lead, hold a grant for, or
# cover (core/training_log_authority). Narrows live behaviour, so it starts off.
SESSION_LOGGING_RESTRICTED = "session_logging_restricted"
# Founder, 15 Nov 2026: calendar import of current lesson and training schedules (core/calendar_import); off until built.
CALENDAR_IMPORT = "calendar_import"
CALENDAR_PRIVATE_LINKS = "calendar_private_links"  # requires calendar_import, separate founder activation
# FF-15-R005/R006 (lead, 16 Nov 2026): the Lessons page screens for recording what happened after a lesson and for a
# horse's lesson impact; the APIs they use stay as they are under ``lessons``. Needs ``lessons`` too.
LESSON_REVIEW_SCREENS = "lesson_review_screens"
# FF-14-R002 (lead, 21 Nov 2026): agreement allowances are counted at completion and a family's late cancel
# (core/lesson_allowance); off, needs_review's refusal stands as before. Needs ``lessons`` too.
ALLOWANCE_COUNTING = "allowance_counting"
LESSON_EXTRAS = "lesson_extras"  # Show a booking estimate where the trainer already receives one.


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}


def calendar_link_retention_enabled() -> bool:
    return os.environ.get("CALENDAR_LINK_RETENTION_ENABLED", "").strip().lower() in ("1", "true", "yes")
