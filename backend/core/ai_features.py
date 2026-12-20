"""Per-environment switches for AI group features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each AI feature is
instead named in ``AI_FEATURES``, a comma-separated list set per Render
service. Unset means every AI feature is off, which is the production default.

Lane activation switches that predate this list (``AI_BILLING_DRAFTS_ENABLED``)
keep their meaning: they turn generation on or off. A feature named here never
turns generation on.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "AI_FEATURES"
# FF-38-R004: read and reconcile existing AI invoice preparations while
# generation is off. Leaving it unset is the full suspension: no lane reads.
BILLING_RECOVERY = "billing_recovery"
# FF-38-R003/R005/R006: candidate provenance, clarification and stock truth.
REVIEW_PROVENANCE = "review_provenance"
# FF-38-R001: GET /ai/lanes and the registry-driven AI page.
LANE_REGISTRY = "lane_registry"
# FF-48-R005 (rider half): health consent ledger and observation store.
RIDER_HEALTH = "rider_health"
# FF-30-R012 (explanation half): stored agreement text versions, the version
# each signer saw, and the cited agreement explanation (core/agreement_texts.py).
AGREEMENT_EXPLANATION = "agreement_explanation"
# FF-48-R004 (founder A27, 27 Oct 2026): Apple Watch glance and acknowledgement
# through the paired iPhone (core/watch_glance.py, routes/watch.py).
WATCH = "watch"
# FF-38-R011, approved packages (founder B20, 27 Oct 2026): one name per use case.
ASSISTANT_DAY_PLAN = "assistant_day_plan"  # B1, core/ai_day_plan.py
ASSISTANT_SHIFT_CHANGES = "assistant_shift_changes"  # B4, core/ai_shift_changes.py
ASSISTANT_LESSON_PREP = "assistant_lesson_prep"  # T1, core/ai_lesson_prep.py
ASSISTANT_HORSE_WEEK = "assistant_horse_week"  # O1, core/ai_horse_week.py
ASSISTANT_TRAINING_LOG = "assistant_training_log"  # T2, core/ai_training_log.py
ASSISTANT_OWNER_UPDATE = "assistant_owner_update"  # T3, core/ai_owner_update_draft.py
ASSISTANT_INCIDENT_DRAFT = "assistant_incident_draft"  # B3, core/ai_incident_draft.py
ASSISTANT_OWNER_MESSAGE = "assistant_owner_message"  # O2, core/ai_owner_message.py
ASSISTANT_LESSON_SCHEDULE = "assistant_lesson_schedule"  # T4, core/schedule_change_proposals.py apply
ASSISTANT_BARN_WALK = "assistant_barn_walk"  # B2, core/ai_barn_walk.py
# FF-16-R003 (founder C88, 4 Nov 2026): draft practice checklist items, core/ai_practice_checklist.py
ASSISTANT_PRACTICE_CHECKLIST = "assistant_practice_checklist"
# FF-48-R002 (founder A21, 27 Oct 2026): iOS on-device dictation into typed
# voice transcripts (routes/ai_voice_capture.py, Voice/DictationPlugin.swift).
VOICE_CAPTURE = "voice_capture"
# FD-2026-12-18-01, step 1: the in-app AI assistant's ask-and-find chat (core/assistant). With it off,
# server.py imports nothing from core/assistant and runs none of its start-up checks.
ASSISTANT_CHAT = "assistant_chat"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
