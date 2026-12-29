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
# FF-30-R006: a completed DocuSign agreement is checked against DocuSign and its signed copy and certificate are kept
# privately with their hashes. Only together with ``signature_webhook_gate`` (the check runs from the gated webhook
# path). See core/docusign_signed_copies.py.
DOCUSIGN_SIGNED_COPIES = "docusign_signed_copies"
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
# FF-37 report metric contracts (core/metric_contracts.py), off until the founder turns them on.
REPORT_METRICS = "report_metrics"
# FF-37-R011: each released report file is fingerprinted (sha256 of its bytes, plus a digest of its rows) in its
# ``report_export.generated`` audit entry, so its contents can be proven later. See routes/report_exports.py.
REPORT_RELEASE_INTEGRITY = "report_release_integrity"
# FF-37-R002 / R014: report periods (barn time zone), Summary and Detail views, column choice and group-by, named
# settings and an authorized preview for the report family downloads. See core/report_settings.py.
REPORT_SETTINGS = "report_settings"
# CM-14: new changes to a barn's paperwork renewal interval.
PAPERWORK_RENEWAL = "paperwork_renewal"
# FF-28-R009 PR 1: a person's first open of each wording of a message, on an explicit open only. See core/message_opens.py.
OPENED_STATE = "opened_state"
# FF-28-R009 PR 2 (#1701 item 11): staff ask the people a message names to acknowledge it. See core/message_ack_required.py.
MESSAGE_ACK_REQUIRED = "message_ack_required"
# FF-29-R012 PR 1: a care instruction review notice needs action while the reader's own need for its change is open.
# See core/notification_actions.py. Turned on only once Care's V1-history test is on main (Q8).
INSTRUCTION_REVIEW_ACTIONS = "instruction_review_actions"
# FF-29-R005 PR 1 (#1701 item 12): barn management reads one pulse of current exceptions. See core/manager_pulse.py.
MANAGER_PULSE = "manager_pulse"
# FF-30-R011 PR A (#1701 item 8): a retention run says which legal hold kept what (counts only, never rows).
RETENTION_HOLD_TRACE = "retention_hold_trace"
# FF-30-R011 PR B (#1701 item 8): a record hold also covers the record's package (its audit rows, guardian copies).
AGREEMENT_PACKAGE_HOLDS = "agreement_package_holds"
# FF-28-R001 PR 1 (#1701 item 13): Messages' views (All, Drafts) in the side menu. See routes/messages_views.py.
MESSAGES_NAVIGATION = "messages_navigation"
# FF-30-R013 PR A (#1701 item 16): a signer's copy says the agreement's current version and whether it is newer.
SIGNER_COPY_VERSION_NOTICE = "signer_copy_version_notice"
# FF-29-R012 PRs 2 and 3 (#1701 item 15): saves and acknowledgments say which version they are of.
PREFERENCE_VERSION_CHECK = "preference_version_check"
# FF-28-R001 PR 3 (#1701 item 13): a participant reply tells the conversation's other readers in the app (bell only).
PARTICIPANT_REPLY_NOTICES = "participant_reply_notices"
# FF-30-R001 PR A (#1701 item 17): an agreement is issued only from an approved template; nothing approves one yet.
APPROVED_TEMPLATE_ISSUANCE = "approved_template_issuance"
# FF-28-R008 PR 3 (#1701 item 14): a reply goes out only while everyone on it has a current tie to the sender. See
# core/current_contact_replies.py.
CURRENT_CONTACT_REPLIES = "current_contact_replies"
# FF-30-R002 PR B (#1701 item 18): an in-house acknowledgement is accepted or refused in the app, bound to its text.
ACKNOWLEDGEMENT_RECEIPTS = "acknowledgement_receipts"
# FF-30-R009 PR A (#1701 item 19): a signed agreement changes only through an amendment the signer approves, which makes
# a new draft for signature. See core/agreement_amendments.py.
AGREEMENT_AMENDMENTS = "agreement_amendments"
# Phone notifications PR 1 (#1701, the lead's answers 8021908937): safety, welfare and emergency notices, and same-day
# changes the reader keeps on, reach their phone as a generic push. See core/phone_notifications.py.
PHONE_NOTIFICATIONS = "phone_notifications"
# FF-29-R011 PR 1 (#1701, the lead's answers 8128195844): an email the email service delivered or bounced, by its own
# signed event, kept apart from the service accepting it. Only with ``dispatch_ledger`` too. See
# core/notification_email_evidence.py.
EMAIL_DELIVERY_EVIDENCE = "email_delivery_evidence"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
