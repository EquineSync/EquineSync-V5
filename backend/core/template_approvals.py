"""FF-30-R001 PR A (COMMS_FEATURES=approved_template_issuance; #1701 item 17): an agreement is issued only from an
approved template.

The source row: "Missing selection policy leaves issuance unavailable and identifies source-custodian dependency."
Nothing approves a template yet. Who may (the lead's Q11, the founder's CM-11) and what an approval binds to (the
template, or the text version and hash sent) come with the accession writer in PR 2, which also reads its record here.
Until then every template's approval state is the same, read-only, and with the switch on, creating a request, sending
it, the older sandbox-envelope route, and offering an in-house acknowledgement in the app (FF-30-R002 PR B) each refuse
before anything is written. The lead's Q35 ruling keeps this switched: unswitched it would refuse every barn's new
agreement until a template can be approved. The switch goes on with that writer.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import HTTPException

from core import comms_features

CODE = "approval_profile_needed"
DEPENDENCY = "template_approval_policy"
WAITS = "Issuing waits on template approval, which isn't set up: who approves an agreement template is still being decided."
CREATE = "This template isn't approved for issuing yet, so no request was created."
SEND = "This agreement's template isn't approved for issuing yet, so it wasn't sent."
# FF-30-R002 PR B: offering an in-house acknowledgement in the app issues it too (marked sent, the person told).
OFFER = "This acknowledgement's template isn't approved for issuing yet, so it wasn't offered."
NOT_APPROVED = {"state": CODE, "message": "Not approved for issuing: template approval isn't set up yet."}


def enabled() -> bool:
    return comms_features.enabled(comms_features.APPROVED_TEMPLATE_ISSUANCE)


def state(template: Dict[str, Any]) -> Dict[str, str]:
    """The template's approval, read-only. No approval can be written yet, so every template needs one."""
    return dict(NOT_APPROVED)


def refusal(template: Optional[Dict[str, Any]], *, refused: str) -> Optional[Dict[str, str]]:
    """Why nothing may be issued from this template (None when it may be). A missing template is not approved."""
    if enabled() and state(template or {})["state"] == CODE:
        return {"code": CODE, "dependency": DEPENDENCY, "message": f"{refused} {WAITS}"}
    return None


def require(template: Dict[str, Any], *, refused: str) -> None:
    """Refuse issuing from a template that isn't approved, naming what issuing waits on. Writes nothing."""
    detail = refusal(template, refused=refused)
    if detail:
        raise HTTPException(status_code=409, detail=detail)
