"""View-only sign-ups (founder, 12 Nov 2026: "perspective horse owners would be read-only accounts, so no card needed";
"Other sign in s are read-only"; plan and rulings: read-only-trial-plan.md). Behind ``IDENTITY_FEATURES=read_only_profiles``;
while it is off nothing here changes a response.

A Prospective Horse Owner or Other sign-up (enrollment paths ``limited_trial_prospective_owner`` and
``limited_trial_other``) can view what an owner or seller shares with it. One write gate, in ``core.auth.get_current_user``,
refuses any POST, PUT, PATCH or DELETE it makes in its own private workspace with 403 ``read_only_account``, except the
explicit allowlist below. Read-only belongs to the public profile, not the person (lead ruling 3, 12 Nov):

- a request acting in a barn, decided from what the server resolved (the home barn an invitation or an approved join
  set, or the ``X-Active-Barn`` membership ``core.active_barn.apply_active_barn`` checked), is not gated, whatever role
  the barn granted, a client ``horse_owner`` included (founder 21j, 14 Nov 2026: "21j yes in that barn");
- the client never decides it: the header is honoured only after the membership check.

Converting to a paying Horse Owner (``convert_on_paid_plan``) happens in the subscription webhooks, never on a return page.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

FEATURE = "read_only_profiles"
ENV_VAR = "IDENTITY_FEATURES"
READ_ONLY_PATHS = frozenset({"limited_trial_prospective_owner", "limited_trial_other"})
READ_ONLY_ROLE = "horse_owner"
CONVERTED_PATH = "individual_owner"
REFUSAL = {"code": "read_only_account",
           "message": "This account can view what others share with it. To add or change records, choose a Horse Owner plan."}
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Writes a view-only account keeps (plan section 1), by method and route template, never the URL.
ALLOWED_PREFIXES = ("/api/auth/",)   # signing in and out, verification, password reset, MFA
ALLOWED = frozenset({
    # leaving, and their own data
    ("POST", "/api/account/delete"),
    ("POST", "/api/account/private-closure-export"),
    ("POST", "/api/account/private-closure-export/download"),
    ("POST", "/api/account/private-closure-export/{draft_id}/attachments"),
    ("POST", "/api/account/private-closure-export/{draft_id}/{attachment_id}/download"),
    # preferences and the bell
    ("PUT", "/api/notifications/preferences"),
    ("POST", "/api/notifications/push-token"),
    ("POST", "/api/notifications/push-token/disable"),
    ("POST", "/api/notifications/read-all"),
    ("POST", "/api/notifications/{notif_id}/read"),
    # support
    ("POST", "/api/support/tickets"),
    # becoming a paying owner
    ("POST", "/api/subscriptions/checkout"),
    ("POST", "/api/subscriptions/customer-portal"),
    # their own profile
    ("PATCH", "/api/owner-intake/profile"),
    ("POST", "/api/owner-intake/profile/save-commands"),
    # asking to join a barn (approval is the barn's), and withdrawing the ask
    ("POST", "/api/barn-access/requests"),
    ("POST", "/api/barn-access/requests/{request_id}/withdraw"),
    # the private drafts those forms keep while they are filled in (never an attachment bound to a record)
    ("POST", "/api/recovery-drafts/open"),
    ("PUT", "/api/recovery-drafts/{draft_id}"),
    ("DELETE", "/api/recovery-drafts/{draft_id}"),
    ("POST", "/api/recovery-drafts/dispositions"),
    ("POST", "/api/recovery-drafts/{draft_id}/branches"),
    ("POST", "/api/recovery-drafts/{draft_id}/restore"),
})


def enabled(env: Optional[Dict[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def is_read_only_profile(user: Optional[Dict[str, Any]]) -> bool:
    """The public profile is a view-only one (the enrollment path never changes after sign-up, except on conversion)."""
    return bool(user) and str(user.get("enrollment_path") or "").strip() in READ_ONLY_PATHS


def acting_in_private_workspace(user: Dict[str, Any]) -> bool:
    """The request runs in the person's own workspace, as the server resolved it (home barn, then a checked
    X-Active-Barn). Anywhere else, a barn granted them the role they act in."""
    from core.billing_workspace import personal_workspace_id
    return str(user.get("barn_id") or "") == str(personal_workspace_id(user) or "")


def _route_key(request: Any):
    route = request.scope.get("route") if hasattr(request, "scope") else None
    return (request.method, getattr(route, "path_format", None))


def allowed(request: Any) -> bool:
    method, template = _route_key(request)
    if template is None:
        return False
    return (method, template) in ALLOWED or any(template.startswith(p) for p in ALLOWED_PREFIXES)


def refuses(user: Dict[str, Any], request: Any) -> bool:
    if not enabled() or request is None or str(getattr(request, "method", "")).upper() not in WRITE_METHODS:
        return False
    if not is_read_only_profile(user) or not acting_in_private_workspace(user):
        return False
    return not allowed(request)
