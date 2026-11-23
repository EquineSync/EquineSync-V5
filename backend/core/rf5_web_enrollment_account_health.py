from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List


ROOT = Path(__file__).resolve().parents[2]

# FD-2026-09-09-30: the public selector lists the thirteen profile types in
# the founder's order (core/signup_profile_types.py is the source; the
# frontend mirrors it in frontend/src/lib/enrollmentPaths.js).
REQUIRED_ENROLLMENT_PATHS = {
    "horse_owner": {"role": "horse_owner", "phase": "RF7", "terms": ["private land", "family", "informal care"]},
    "horse_trainer": {"role": "trainer", "phase": "RF9", "terms": ["Specialties", "Service area"]},
    "horse_trainer_lesson_program": {"role": "trainer", "phase": "RF9", "terms": ["Disciplines taught"]},
    "equine_facility_owner": {"role": "barn_owner", "phase": "RF5/RF12",
                              "terms": ["Facility name", "Services offered", "Approximate capacity"]},
    "equine_facility_manager": {"role": "barn_owner", "phase": "RF5/RF12", "terms": ["Facility name", "Services offered"]},
    "veterinarian_equine_health_professional": {"role": "service_provider", "phase": "RF10", "terms": ["License", "Service area"]},
    "farrier": {"role": "service_provider", "phase": "RF10", "terms": ["License", "Service area"]},
    "bodyworker": {"role": "service_provider", "phase": "RF10", "terms": ["Service area"]},
    "other_equine_service_provider": {"role": "service_provider", "phase": "RF10", "terms": ["Service type", "Service area"]},
    "rider_lesson_participant": {"role": "rider", "phase": "RF7",
                                 "terms": ["Date of birth", "Facility name and point of contact", "Facility or trainer phone",
                                           "Facility city and state"]},
    "parent_guardian_of_rider": {"role": "parent", "phase": "RF7",
                                 "terms": ["Facility name and point of contact", "Facility or trainer phone",
                                           "Facility city and state"]},
    "prospective_horse_owner": {"role": "horse_owner", "phase": "RF7", "terms": ["What you are looking for"]},
    "other": {"role": "horse_owner", "phase": "RF7", "terms": ["Your connection to horses"]},
}

MAIN_ENROLLMENT_ORDER = list(REQUIRED_ENROLLMENT_PATHS)

# Staff stay invite-first (FD-30 ruling); riders over 18 and guardians now have public types.
INVITE_ONLY_PUBLIC_ROLES = ["groom", "working_student", "staff", "barn_staff"]

REQUIRED_ADMIN_PORTAL_ROUTES = [
    "users",
    "approvals",
    "facilities",
    "subscriptions",
    "billing",
    "support",
    "alerts",
    "reports",
    "integrations",
    "settings",
    "audit-logs",
]

FOUNDER_DECISIONS = [
    {
        "decision": "Accept the first public enrollment path order and labels.",
        "status": "decided 2026-09-10",
        "phase": "RF5, RF7, RF9, RF10",
        "notes": "FD-2026-09-09-30 (revised): sign-up profile types, in order: Horse Owner; Horse Trainer; Horse "
                 "Trainer with Rider Lesson Program; Equine Facility Owner and Equine Facility Manager (each with "
                 "select-all-that-apply services: Boarding, Training, Breeding, Riding Lesson Provider Western, "
                 "English, or Combination, each lesson option asking for disciplines; Other; Combination for the "
                 "owner); Veterinarian / Equine Health Professional; Farrier; Bodyworker; Other Equine Service "
                 "Provider (specify); Rider / Lesson Program Participant (over 18); Parent / Guardian of Rider; "
                 "Prospective Horse Owner; Other. Riders over 18 and guardians sign up publicly into the "
                 "limited-trial posture and must give the facility name, the facility point of contact, the "
                 "facility or trainer phone, and the facility's city and state. Built 10 Sep 2026: "
                 "core/signup_profile_types.py, routes/auth.py profile_type, enrollmentPaths.js, Enrollment.jsx, "
                 "Signup.jsx, docs/SIGNUP_PROFILE_TYPES.md. "
                 "Founder decision, 10 Sep 2026, replacing the 9 Sep default.",
    },
    {
        "decision": "Decide which critical signup fields become required by path.",
        "status": "decided 2026-09-09",
        "phase": "RF5, RF7, RF9, RF10",
        "notes": "FD-2026-09-09-06: required fields per path recorded in "
                 "docs/FOUNDER_DECISIONS_2026-09-09.md; server-side validation is a build item. Previously: "
                 "RF5 lists critical data without adding backend validation or deeper enrollment schemas.",
    },
    {
        "decision": "Decide whether trainer and service-provider self-signup stays review-gated.",
        "status": "decided 2026-09-09",
        "phase": "RF9, RF10",
        "notes": "FD-2026-09-09-07: pending-review at launch with a one-business-day admin SLA. Previously: "
                 "Existing signup marks trainer, barn owner, and service provider roles pending review. "
                 "Superseded on 12 Nov 2026 by FD-2026-11-12-01 (docs/FOUNDER_DECISIONS_2026-11-12.md): no "
                 "public sign-up is held for review.",
    },
    {
        "decision": "Accept rider, guardian, and staff access as invite-first with a limited-trial fallback.",
        "status": "decided 2026-09-09",
        "phase": "RF5, RF7, RF18",
        "notes": "Confirmed by the founder on 9 Sep 2026: riders, guardians and staff stay invite-first. "
                 "Previously: RF5 records the fallback but does not enforce limited-trial access caps "
                 "server-side.",
    },
    {
        "decision": "Accept leasee invites as owner/trainer controlled with owner oversight preserved.",
        "status": "decided 2026-09-09",
        "phase": "RF7",
        "notes": "FD-2026-09-09-08: confirmed; the grant/revocation model with audit history is launch scope. "
                 "Previously: RF5 records the leasee policy only; RF7 must implement the grant and revocation "
                 "model.",
    },
    {
        "decision": "Accept admin account-health inventory as RF5 opening evidence only.",
        "status": "decided 2026-09-10",
        "phase": "RF5",
        "notes": "FD-2026-09-09-31 (revised): the EquineSync admin surface exists so EquineSync employees and the "
                 "founder can manage the platform, assist clients and users, gain detailed insight into each "
                 "feature's function and usability, and resolve users' issues, with the backend access needed to "
                 "reach any account and any information on the platform, audited. 'Admin' means an EquineSync "
                 "employee (platform role); 'Barn Admin' means a client facility administrator; the two are to be "
                 "named distinctly everywhere. The RF5 inventory is the opening slice of that surface. "
                 "Founder decision, 10 Sep 2026, replacing the 9 Sep default.",
    },
]


@dataclass(frozen=True)
class ProofRow:
    key: str
    status: str
    evidence: str
    next_action: str


def _read(root: Path, path: str) -> str:
    return (root / path).read_text(encoding="utf-8")


def _contains_all(source: str, needles: Iterable[str]) -> bool:
    return all(needle in source for needle in needles)


def _status_counts(rows: Iterable[ProofRow]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    return counts


def build_rf5_readiness(root: Path = ROOT) -> Dict[str, object]:
    app_routes = _read(root, "frontend/src/App.js")
    landing = _read(root, "frontend/src/pages/Landing.jsx")
    login = _read(root, "frontend/src/pages/Login.jsx")
    signup = _read(root, "frontend/src/pages/Signup.jsx")
    enrollment = _read(root, "frontend/src/pages/Enrollment.jsx")
    enrollment_paths = _read(root, "frontend/src/lib/enrollmentPaths.js")
    auth = _read(root, "backend/routes/auth.py")
    signup_rules_src = _read(root, "backend/core/signup_requirements.py")

    order_positions = [
        enrollment_paths.find(f'id: "{path_id}"')
        for path_id in MAIN_ENROLLMENT_ORDER
    ]
    order_ok = all(position >= 0 for position in order_positions) and order_positions == sorted(order_positions)

    missing_paths: List[str] = []
    for path_id, expected in REQUIRED_ENROLLMENT_PATHS.items():
        checks = [
            f'id: "{path_id}"',
            f'role: "{expected["role"]}"',
            f'data-testid={{`enrollment-path-${{path.id}}`}}',
        ]
        checks.extend(expected["terms"])
        if not _contains_all(enrollment_paths + enrollment, checks):
            missing_paths.append(path_id)

    missing_admin_routes = [
        route for route in REQUIRED_ADMIN_PORTAL_ROUTES if f'path="{route}"' not in app_routes
    ]

    rows = [
        ProofRow(
            key="public_enrollment_route",
            status="ready" if 'path="/enroll"' in app_routes and 'import Enrollment from "./pages/Enrollment"' in app_routes else "blocked",
            evidence="`/enroll` is registered as a public route before credential collection.",
            next_action="RF18 should run end-to-end enrollment UAT across supported device sizes.",
        ),
        ProofRow(
            key="home_signup_entry_points_preserve_enrollment_context",
            status="ready"
            if "goToEnrollment" in landing
            and "LANDING_ROLE_SIGNUP_PATHS" in landing
            and "/signup?profile_type=horse_owner&role=horse_owner" in landing
            and "/signup?profile_type=equine_facility_owner&role=barn_owner" in landing
            and "/signup?profile_type=veterinarian_equine_health_professional&role=service_provider" in landing
            and "/signup?profile_type=horse_trainer&role=trainer" in landing
            and "signupPathForTier" in landing
            and "tier=${encodedTier}" in landing
            and "`?path=${roleId}`" not in landing
            and 'params.get("tier")' in signup
            and "PLAN_TIER_TO_ROLE" in signup
            else "blocked",
            evidence="Landing broad Join actions route to `/enroll`, while concrete role cards and pricing CTAs route directly to canonical `/signup` URLs with enrollment, role, and tier context preserved.",
            next_action="RF18 should verify each public landing selection opens the matching signup path and membership preselection.",
        ),
        ProofRow(
            key="login_signup_entry_point",
            status="ready" if 'to="/enroll"' in login and 'data-testid="login-join-link"' in login else "blocked",
            evidence="The sign-in page now gives no-account users a Join EquineSync action.",
            next_action="RF18 should test the login-to-enrollment path with analytics and support instrumentation.",
        ),
        ProofRow(
            key="required_enrollment_paths_inventory",
            status="ready" if not missing_paths and order_ok else "blocked",
            evidence=f"{len(REQUIRED_ENROLLMENT_PATHS)} required enrollment paths are declared with role mapping and needed signup information without public RF labels.",
            next_action="RF7/RF9/RF10 should deepen the owner, trainer, and provider workflows without changing RF5 claims.",
        ),
        ProofRow(
            key="invite_only_roles_excluded_from_public_enrollment",
            status="ready"
            if "Barn staff without an invite?" in enrollment
            and "limited seven-day" in enrollment + enrollment_paths
            and "Staff accounts remain invitation-based" in landing
            and 'id: "rider"' not in landing
            and 'id: "rider_lesson_participant"' in enrollment_paths
            and 'id: "parent_guardian_of_rider"' in enrollment_paths
            and "facility_or_provider_contact" in signup
            and "signup-step-limited-trial" in signup
            and "signup-finish-limited-trial" in signup
            and "Continue with limited access" in signup
            and "14-day free trial" in signup.split('!enrollmentContext?.limitedAccess', 1)[-1]
            and all(f'role: "{role}"' not in enrollment_paths for role in INVITE_ONLY_PUBLIC_ROLES)
            else "blocked",
            evidence="Staff accounts are not public main enrollment paths; RF5 offers invite guidance and the limited individual-owner branch for staff, while riders over 18 and guardians have their own public limited-trial profile types (FD-2026-09-09-30).",
            next_action="RF7/RF18 must implement and test the limited-trial/access-cap semantics before stronger claims.",
        ),
        ProofRow(
            key="required_signup_fields_enforced_per_path",
            status="ready"
            if "signup_rules.validate_marketplace_signup(" in auth
            and 'raise HTTPException(422, {' in auth
            and '"code": "signup_fields_required"' in auth
            and "DECIDED_PATH_ROLES" in signup_rules_src
            and all(f'"{role}"' in signup_rules_src
                    for role in ("horse_owner", "trainer", "barn_owner", "service_provider"))
            and "accept_terms" in signup and "accept_privacy" in signup
            and "REQUIRED_PATH_ROLES" in signup
            else "blocked",
            evidence="FD-2026-09-09-06: phone, country/state, the per-path profile fields, and consent are required "
                     "server-side on /auth/signup for the four decided paths (core/signup_requirements.py) and "
                     "collected by the sign-up page before the account is created.",
            next_action="RF18 verifies each path's required fields on the official staging service.",
        ),
        ProofRow(
            key="signup_receives_enrollment_context",
            status="ready"
            if _contains_all(
                signup,
                [
                    "useSearchParams",
                    "ENROLLMENT_CONTEXT_BY_ID",
                    "selectedEnrollment",
                    'navigate("/enroll", { replace: true })',
                    "signup-change-role-path",
                    "signup-enrollment-context",
                    "enrollment_path",
                    'to="/enroll"',
                ],
            )
            and "pickRole" not in signup
            else "blocked",
            evidence="Signup requires enrollment context, locks the public role to the selected path, and displays a changeable enrollment context.",
            next_action="Decide which path data becomes server-validated in RF7/RF9/RF10.",
        ),
        ProofRow(
            key="leasee_invite_caveat_recorded",
            status="ready"
            if "LEASEE_INVITE_RULE" in enrollment_paths
            and "Leasee access" in enrollment
            and "horse owner or the horse's assigned trainer" in enrollment_paths
            and "not opened as a public enrollment path" in enrollment
            else "blocked",
            evidence="Leasee access is recorded as invite-only from owner or assigned trainer while preserving owner oversight.",
            next_action="RF7 must implement leasee invite/grant semantics before leasee access is claimed live.",
        ),
        ProofRow(
            key="signup_backend_contract_not_expanded",
            status="ready" if "class MarketplaceSignupBody(signup_rules.AgreementChoices)" in auth
            and "profile: Optional[dict]" in auth
            and _contains_all(signup_rules_src, ["class AgreementChoices(BaseModel)", "terms_version: Optional[str]",
                                                "privacy_version: Optional[str]", "require_presented_versions(body)"]) else "blocked",
            evidence="The public signup contract carries the versions of both documents shown with the user's choices. Enrollment context remains non-authoritative.",
            next_action="Backend persistence and validation for enrollment-specific data should be explicit future work.",
        ),
        ProofRow(
            key="admin_account_health_inventory",
            status="ready" if not missing_admin_routes else "blocked",
            evidence=f"{len(REQUIRED_ADMIN_PORTAL_ROUTES)} platform-admin support/account-health route surfaces are present for RF5 inventory.",
            next_action="A later RF5 pass can add privacy-scrubbed metrics without exposing sensitive free text.",
        ),
        ProofRow(
            key="public_enrollment_artifacts_hide_internal_phase_labels",
            status="ready"
            if "Depth continues in" not in enrollment
            and "deferredPhase" not in enrollment
            and "deferredPhase" not in enrollment_paths
            and all(phase not in enrollment for phase in ["RF7", "RF9", "RF10"])
            and all(phase not in enrollment_paths for phase in ["RF7", "RF9", "RF10"])
            else "blocked",
            evidence="Public enrollment source data and UI omit RF labels and roadmap phrasing.",
            next_action="Keep RF7/RF9/RF10/RF18 open until those workflows are implemented and tested.",
        ),
    ]

    counts = _status_counts(rows)
    return {
        "phase": "RF5",
        "title": "RF5 Web Enrollment and Account Health Opening Gate",
        "overall_status": "ready" if counts.get("blocked", 0) == 0 else "blocked",
        "status_counts": counts,
        "rows": rows,
        "missing_paths": missing_paths,
        "missing_admin_routes": missing_admin_routes,
        "founder_decisions": FOUNDER_DECISIONS,
    }


def _table(headers: List[str], rows: List[List[str]]) -> str:
    out = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    out.extend("| " + " | ".join(str(cell).replace("\n", " ") for cell in row) + " |" for row in rows)
    return "\n".join(out)


def render_rf5_report(report: Dict[str, object]) -> str:
    rows: List[ProofRow] = report["rows"]  # type: ignore[assignment]
    founder_decisions: List[Dict[str, str]] = report["founder_decisions"]  # type: ignore[assignment]

    lines = [
        "# RF5 Web Enrollment and Account Health Opening Gate Report",
        "",
        "Phase: `RF5`",
        f"Overall status: `{report['overall_status']}`",
        "",
        "## Proof Rows",
        "",
        _table(
            ["Key", "Status", "Evidence", "Next Action"],
            [[row.key, row.status, row.evidence, row.next_action] for row in rows],
        ),
        "",
        "## Enrollment Paths",
        "",
        _table(
            ["Path", "Signup Role", "Deferred Depth Phase"],
            [
                [path_id, value["role"], value["phase"]]
                for path_id in MAIN_ENROLLMENT_ORDER
                for value in [REQUIRED_ENROLLMENT_PATHS[path_id]]
            ],
        ),
        "",
        "## Invite-Only / Limited Trial Caveats",
        "",
        "- Staff accounts are not public main enrollment paths; riders over 18 and guardians enroll publicly into the limited trial.",
        "- Those users should normally enroll from a trainer, barn owner, barn manager, or boss invite.",
        "- RF5 records a limited seven-day individual-owner trial option when contact information for a facility, trainer, or provider is supplied.",
        "- Leasee access must be invite-only from the horse owner or assigned trainer while owner oversight remains intact.",
        "",
        "## Account-Health Inventory",
        "",
        _table(
            ["Admin Route", "RF5 Status"],
            [[f"/admin/portal/{route}", "inventory present"] for route in REQUIRED_ADMIN_PORTAL_ROUTES],
        ),
        "",
        "## Founder Decision Rows",
        "",
        _table(
            ["Decision", "Status", "Phase", "Notes"],
            [
                [
                    item["decision"],
                    item["status"],
                    item["phase"],
                    item["notes"],
                ]
                for item in founder_decisions
            ],
        ),
        "",
        "## Boundaries",
        "",
        "- RF5 adds the public web enrollment selector and routes home/login Join actions to it.",
        "- RF5 lists the thirteen FD-2026-09-09-30 profile types in the founder's order, from Horse Owner to Other.",
        "- RF5 records account-health/admin surfaces as inventory evidence only.",
        "- RF5 does not add backend enrollment schemas, limited-trial enforcement, leasee grants, billing intervention mutations, provider grants, trainer operating workflows, owner-portal depth, or RF18 UAT acceptance.",
        "- Trainer and service-provider marketplace signup were review-gated when RF5 opened. FD-2026-11-12-01 "
        "(12 Nov 2026) removed that hold: a new sign-up is active at once, in its own workspace.",
        "",
    ]
    return "\n".join(lines)
