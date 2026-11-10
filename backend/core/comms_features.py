"""Per-environment switches for Communications features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each Communications
feature is instead named in ``COMMS_FEATURES``, a comma-separated list set per
Render service. Unset means every Communications feature is off, which is the
production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "COMMS_FEATURES"
SIGNATURE_WEBHOOK_GATE = "signature_webhook_gate"
BROADCASTS = "broadcasts"
MESSAGE_CORRECTIONS = "message_corrections"
# Founder C47 (who may message a minor). ``minor_sender_policy`` puts the rule in effect;
# ``minor_sender_policy_setup`` only opens the settings and the age prompt so barns can get
# ready first (the rule implies it). See core/minor_sender_policy.py.
MINOR_SENDER_POLICY = "minor_sender_policy"
MINOR_SENDER_POLICY_SETUP = "minor_sender_policy_setup"
# Founder, 4 Nov 2026: a person may discard a saved reply they can no longer open.
SAVED_REPLY_DISCARD = "saved_reply_discard"
# Founder, 4 Nov 2026: an adult horse owner may start a conversation about their own horse.
OWNER_CONVERSATIONS = "owner_conversations"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
