"""Centralized permission capability map (Phase 4A).

Lightweight RBAC: a *capability* is a ``"resource:action"`` string mapped to the
set of roles allowed to perform it. ``require()`` raises 403 when the capability
is missing; unknown capabilities fail **closed** (deny).

Phase 4A scope: this module is DEFINED + unit-tested, and ``require_setup_role``
is re-expressed through it (behavior-IDENTICAL: admin/barn_manager => "barn:manage").
Broad wiring into routes and any tightening of policy is deferred to Phase 4C.
Do NOT add restrictions here that would change current behavior.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, Set

from fastapi import Depends, HTTPException

# Setup/management capability (Stable Owner / Admin / Barn Manager edit
# barn-level setup). The facility owner is management (FD-2026-10-02-43 item
# 6; core/barn_scope.BARN_MANAGEMENT_ROLES); this set omitted the role until
# 10 Oct 2026, so a barn owner could not run setup or invite anyone.
SETUP_ROLES: Set[str] = {"admin", "barn_owner", "barn_manager"}

# Additive role groups used by the Codex feature-backlog surfaces. They are
# intentionally broad enough to preserve existing access while the founder-beta
# routes continue to use their stricter capability gates below.
ADMIN_ROLES: Set[str] = set(SETUP_ROLES)
STAFF_ROLES: Set[str] = {"admin", "barn_manager", "trainer", "groom", "working_student"}
# Assignment targets are not actor capabilities. Founder staff scope includes
# barn owners; do not widen STAFF_ROLES, which also grants unrelated access.
STAFF_ASSIGNMENT_TARGET_ROLES: Set[str] = STAFF_ROLES | {"barn_owner"}
OWNER_ROLES: Set[str] = {"horse_owner", "parent"}
CARE_PARTNER_ROLES: Set[str] = {"veterinarian", "farrier"}

CAPABILITIES: Dict[str, Set[str]] = {
    "barn:manage": set(SETUP_ROLES),
    # Phase 4C — capabilities wired into routes (behavior-identical role sets):
    "service_request:approve": {"admin", "barn_manager", "trainer"},
    "service_request:decline": {"admin", "barn_manager", "trainer"},
    "digest:read_own": {"horse_owner"},
    "admin:access": {"admin"},
    # Phase 4D — barn provisioning (founder/platform admin). The route ALSO
    # enforces caller-in-primary until a real superadmin role exists.
    "barn:create": {"admin"},
    # Phase 5D — read the immutable audit trail (barn-scoped reads).
    "audit:read": {"admin", "barn_manager"},
    # Phase 7A — Owner Update lifecycle (Owner Trust Layer). Additive; scoped to
    # the new /owner-updates routes only — no existing capability/role changed.
    # B12 (#1700, 7506103286, item 2; carried on #1888): a Barn Owner is barn
    # management in their active barn for ordinary owner updates. The care-plan
    # save's "Tell the owner" keeps its own roles (TELL_THE_OWNER_ROLES).
    "owner_update:create": {"admin", "barn_owner", "barn_manager", "trainer"},
    "owner_update:publish": {"admin", "barn_owner", "barn_manager", "trainer"},
    "owner_update:archive": {"admin", "barn_owner", "barn_manager", "trainer"},
    # Phase 7B — review gate for the sensitive-update approval flow.
    "owner_update:review": {"admin", "barn_owner", "barn_manager", "trainer"},
    # Phase 9B-1 — recurring charge (billing template) management. Additive;
    # scoped to the new /recurring-charges routes only.
    "recurring_charge:manage": {"admin", "barn_owner", "barn_manager"},
    # Codex backlog foundations — generic feature-module capabilities.
    # FD-2026-10-02-43: facility owners are management for their barn's
    # operational setup. Keep this correction local to operations capabilities;
    # it does not expand the shared staff group or platform-admin authority.
    "operations:read": STAFF_ROLES | OWNER_ROLES | SETUP_ROLES,
    "operations:write": SETUP_ROLES | {"trainer", "groom"},
    "health:read": STAFF_ROLES | CARE_PARTNER_ROLES,
    "health:write": STAFF_ROLES | CARE_PARTNER_ROLES,
    "financial:read": ADMIN_ROLES,
    "financial:write": ADMIN_ROLES,
    "communication:read": STAFF_ROLES | OWNER_ROLES,
    "communication:write": STAFF_ROLES,
    # Forms and signatures: management's work, so a facility owner too (FD-2026-10-02-43, lead 4 Nov 2026). Their own
    # capability, so the barn owner comes in here without widening communication.
    "document_forms:read": STAFF_ROLES | OWNER_ROLES | {"barn_owner"},
    "document_forms:write": STAFF_ROLES | {"barn_owner"},
    "training:read": STAFF_ROLES | OWNER_ROLES,
    "training:write": {"admin", "barn_manager", "trainer"},
    # G1 A16 (V5F-073): a trainer or manager raises a safety stop from a
    # lesson; only a manager lifts one (the same "manager decides" line as
    # D4 sync-conflict review).
    "safety_stop:raise": {"admin", "barn_manager", "trainer"},
    "safety_stop:lift": {"admin", "barn_manager"},
    # G1 WS-E care (ES-FEAT-CARE-007, -016, -017). C75 (founder, 3 Nov 2026): the barn owner too.
    "care:acknowledge_miss": {"admin", "barn_owner", "barn_manager", "trainer"},
    "stall_rest:manage": {"admin", "barn_owner", "barn_manager", "trainer"},
    # G1 WS-E incidents and welfare (ES-FEAT-INCIDENT-012/-013): anyone on
    # staff escalates or adds evidence; a manager or trainer resolves.
    "incident:escalate": STAFF_ROLES,
    "incident:evidence": STAFF_ROLES,
    "incident:resolve": {"admin", "barn_manager", "trainer"},
    "ai_draft:review": {"admin", "barn_manager", "trainer"},
    "staff:read": ADMIN_ROLES,
    "staff:write": ADMIN_ROLES,
    "automation:read": ADMIN_ROLES | {"trainer"},
    "automation:write": ADMIN_ROLES,
    "integration:read": ADMIN_ROLES,
    "integration:write": ADMIN_ROLES,
    "reporting:read": ADMIN_ROLES | {"trainer"},
    "reporting:write": ADMIN_ROLES,
}

# ----------------------------------------------------------------------
# Admin Portal — Platform-level roles (Admin-1, Feb 2026)
# ----------------------------------------------------------------------
# These live on User.platform_role and are SEPARATE from the existing
# barn-scoped User.role. Existing role="admin" users are NOT auto-elevated
# (per founder direction: barn-admin trust boundary != platform-admin trust
# boundary). Use the bootstrap CLI script to promote the first super_admin.
PLATFORM_ROLES: Set[str] = {
    "super_admin",
    "platform_admin",
    "support_admin",
    "billing_admin",
    "read_only_auditor",
}


def platform_role(user: Dict[str, Any]) -> str:
    """Return the platform_role string for a user, or empty string."""
    return ((user or {}).get("platform_role") or "").strip().lower()


def has_platform_role(user: Dict[str, Any], *allowed: str) -> bool:
    """True iff the user has any of the supplied platform_role values."""
    pr = platform_role(user)
    if not pr or pr not in PLATFORM_ROLES:
        return False
    if not allowed:
        return True  # any platform role
    return pr in {a.lower() for a in allowed}


def is_platform_admin(user: Dict[str, Any]) -> bool:
    """Shorthand: any valid platform role grants admin portal access."""
    return platform_role(user) in PLATFORM_ROLES


# P01-E: the exact denial messages this gate builds, so core/audit_route.py can
# skip the denial it has already scheduled rather than guessing by text.
PLATFORM_DENIAL_MESSAGE_PREFIXES = ("Platform admin access required", "Platform role required: ")


def require_platform_role(user: Dict[str, Any], *allowed: str) -> None:
    """Gate. 403 + audit denial when the caller lacks the platform role.

    Empty `allowed` means "any valid platform role." Otherwise pass an
    explicit allowlist like require_platform_role(user, "super_admin",
    "billing_admin").
    """
    if has_platform_role(user, *allowed):
        # The role check passed: this request's audit rows that name no barn, a refusal from the session step below
        # included, are filed with the platform (core.audit.build_entry).
        from core.logging_config import mark_platform_gated
        mark_platform_gated()
        # P01-D (D-03): the role is necessary, not sufficient. The request must
        # be on an ok privileged session (enrolled, MFA proven on this session,
        # within the idle and absolute windows, not revoked); refused otherwise
        # with the X-Privileged-Session code. Imported here: privileged_session
        # depends on this module for the role table.
        from core import privileged_session
        privileged_session.enforce(user)
        privileged_session.touch_activity(user)
        return
    message = (
        PLATFORM_DENIAL_MESSAGE_PREFIXES[0]
        if not allowed
        else f"{PLATFORM_DENIAL_MESSAGE_PREFIXES[1]}{', '.join(sorted(set(allowed)))}"
    )
    try:
        from core.audit import record_denial as _rd
        _rd(user, "admin:portal_access", message)
    except Exception:  # pragma: no cover
        pass
    raise HTTPException(status_code=403, detail=message)

# Per-capability denial messages preserve the exact wording used by the existing
# guards so swapping them in later (Phase 4C) is behavior-identical.
_DENY_MESSAGES: Dict[str, str] = {
    "barn:manage": "Owner / Barn Manager access required",
    "service_request:approve": "Insufficient role to approve service requests",
    "service_request:decline": "Insufficient role to decline service requests",
    "digest:read_own": "Owner accounts only",
    "admin:access": "Admin only",
    "barn:create": "Admin access required to create barns",
    "audit:read": "Admin/Manager access required to view audit logs",
    "owner_update:create": "Insufficient role to manage owner updates",
    "owner_update:publish": "Insufficient role to publish owner updates",
    "owner_update:archive": "Insufficient role to archive owner updates",
    "owner_update:review": "Insufficient role to review owner updates",
    "recurring_charge:manage": "Insufficient role to manage recurring charges",
    "ai_draft:review": "AI draft review access required",
}


def user_role(user: Dict[str, Any]) -> str:
    return (user or {}).get("role") or ""


def has_capability(user: Dict[str, Any], capability: str) -> bool:
    allowed = CAPABILITIES.get(capability)
    if allowed is None:
        return False  # fail closed on unknown capability
    if user_role(user) in allowed:
        return True
    # G1 WS-E (ES-FEAT-IDENTITY-012): a capability delegated to this user for
    # a window, merged into the session by the auth dependency each request.
    return capability in (user.get("delegated_capabilities") or ())


def can(user: Dict[str, Any], capability: str) -> bool:
    return has_capability(user, capability)


def require(user: Dict[str, Any], capability: str) -> None:
    if not has_capability(user, capability):
        message = _DENY_MESSAGES.get(capability, "Insufficient permissions")
        # Phase 5B: emit a fire-and-forget `permission.denied` audit event for the
        # centralized capability gates. Behavior-identical — same 403, same message;
        # the audit write never blocks or alters this denial.
        try:
            from core.audit import record_denial
            record_denial(user, capability, message)
        except Exception:  # pragma: no cover - audit must never break require()
            pass
        raise HTTPException(status_code=403, detail=message)


def refuse(user: Dict[str, Any], capability: str) -> None:
    """``require``'s refusal, word for word and with the same denial audit, for a check that also asks about the
    record (``core.delegation.require_for_horse``). ``require`` keeps its own: RF1's source proof reads it there."""
    message = _DENY_MESSAGES.get(capability, "Insufficient permissions")
    try:
        from core.audit import record_denial
        record_denial(user, capability, message)
    except Exception:  # pragma: no cover - audit must never break a refusal
        pass
    raise HTTPException(status_code=403, detail=message)


def require_capability(
    capability: str,
    get_current_user: Callable[..., Any],
) -> Callable[..., Any]:
    """Return a FastAPI dependency for a fixed capability gate."""

    async def _require_capability(user: Dict[str, Any] = Depends(get_current_user)):
        require(user, capability)
        return user

    _require_capability.__name__ = f"require_capability_{capability.replace(':', '_')}"
    _require_capability.equinesync_capability = capability
    return _require_capability


def require_setup_role(user: Dict[str, Any]) -> None:
    """Behavior-identical re-expression of the existing setup-role guard."""
    require(user, "barn:manage")


def require_permission(user: Dict[str, Any], capability: str) -> None:
    """Compatibility wrapper for Codex backlog routes."""
    require(user, capability)


def require_any(user: Dict[str, Any], capabilities: Iterable[str]) -> None:
    if not any(can(user, capability) for capability in capabilities):
        raise HTTPException(status_code=403, detail="Permission denied")
