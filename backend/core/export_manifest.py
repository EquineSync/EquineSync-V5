"""FF-43-R001 (IDENTITY_FEATURES=export_manifest): the own-data export says what it holds and what it leaves out.

With the switch on, ``GET /api/account/export`` (core/account_lifecycle.export_user_data) carries a ``manifest`` right
after ``generated_at``:
- ``manifest_version``;
- ``sections``: every section in the file, in the file's order, with how many records it holds, which barns its
  records come from, and whether it reached the export's limit (the section's ``cut_off``). A section made of parts
  (subscription history, rider health) counts each part. A section that could not be read says so, with no count;
- ``withheld``: the kinds of record the export leaves out, each named with the reason.

The manifest describes the file it is in and reads nothing else. With the switch off the file is exactly as before.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Optional

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "export_manifest"
MANIFEST_VERSION = 1

# Keys of the file that describe it rather than hold records.
NOT_SECTIONS = ("generated_at", "manifest", "cut_off", "note")

# Which barns each section's records come from (core/account_lifecycle.export_user_data). The person's own account is
# its own scope. A section the export adds later is given no scope until it is placed here.
ACCOUNT = "account"
CURRENT_BARN = "current_barn"
EVERY_BARN = "every_barn"
SCOPES = {
    "account": ACCOUNT,
    "owners": CURRENT_BARN, "riders": CURRENT_BARN, "student_profiles": CURRENT_BARN, "guardian_links": CURRENT_BARN,
    "guardian_workflow_consents": CURRENT_BARN, "incidents": CURRENT_BARN, "horses_owned_reference": CURRENT_BARN,
    "audit_log_about_me": CURRENT_BARN,
    "invoices": EVERY_BARN, "guardian_terms_agreements_given": EVERY_BARN,
    "guardian_terms_agreements_about_me": EVERY_BARN, "subscription_history": EVERY_BARN, "rider_health": EVERY_BARN,
    "owner_tack": EVERY_BARN, "recurring_orders": EVERY_BARN, "report_settings": EVERY_BARN,
    "provider_credentials": EVERY_BARN, "emergency_care_clause_approvals": EVERY_BARN,
    "emergency_care_clause_approvals_about_me": EVERY_BARN, "assistant_daily_counts": EVERY_BARN,
    "assistant_answer_reports": EVERY_BARN,
}

# What the export leaves out, and why, in the order the manifest lists them.
WITHHELD = (
    ("records_about_others",
     "Records you created about other people, such as a student's profile or a bill you raised. They are kept for "
     "the person they are about."),
    ("what_others_wrote",
     "What other people wrote about you or in your records, such as staff notes, the reasons they gave and who made "
     "a change. Your records are here without it."),
    ("other_barns",
     "In some sections, records about you that a barn other than your current one keeps. The list of sections says "
     "which hold your current barn's records and which hold those from every barn."),
    ("messages", "Messages you sent or received. They are not in this export yet."),
    ("horse_records",
     "Horses' full records. The horses you own are listed by name and record id only, because a horse's record is "
     "not your personal data."),
    ("correction_history", "The history of corrections to records. It stays with the record that was corrected."),
    ("activity_details",
     "The details kept with each entry in your activity log, which can be about other people's records. The log says "
     "what you did and when."),
    ("sign_in_secrets", "Your password, two-step sign-in codes and sign-in sessions. They are never exported."),
)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _entry(name: str, value: Any, cut_off: Mapping[str, Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"section": name, "scope": SCOPES.get(name)}
    if isinstance(value, dict) and value.get("unavailable") is True:
        entry.update(records=None, unavailable=True)
        return entry
    if isinstance(value, list):
        entry["records"] = len(value)
    elif isinstance(value, dict) and any(isinstance(part, list) for part in value.values()):
        parts = {key: len(part) for key, part in value.items() if isinstance(part, list)}
        entry.update(records=sum(parts.values()), parts=parts)
    else:
        entry["records"] = 1 if value else 0
    entry["cut_off"] = bool(cut_off.get(name)) or (isinstance(value, dict) and value.get("complete") is False)
    return entry


def build(out: Mapping[str, Any]) -> Dict[str, Any]:
    """The manifest of an assembled export ``out``."""
    cut_off = out.get("cut_off") if isinstance(out.get("cut_off"), dict) else {}
    sections: List[Dict[str, Any]] = [_entry(name, value, cut_off) for name, value in out.items()
                                      if name not in NOT_SECTIONS]
    return {"manifest_version": MANIFEST_VERSION, "sections": sections,
            "withheld": [{"category": category, "reason": reason} for category, reason in WITHHELD]}


def with_manifest(out: Dict[str, Any]) -> Dict[str, Any]:
    """``out`` with its manifest right after ``generated_at``; every other key as it was, in its order."""
    manifest = build(out)
    rest = {key: value for key, value in out.items() if key not in ("generated_at", "manifest")}
    return {"generated_at": out.get("generated_at"), "manifest": manifest, **rest}
