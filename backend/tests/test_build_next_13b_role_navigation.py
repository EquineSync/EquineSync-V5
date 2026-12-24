"""Build-Next-13B role navigation contract checks."""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"
README = ROOT / "BUILD_NEXT_13B_ROLE_NAVIGATION_README.md"
ROLE_NAV = FRONTEND / "lib" / "roleNavigation.js"
SIDEBAR = FRONTEND / "components" / "Sidebar.jsx"
SIDEBAR_NAV = FRONTEND / "components" / "useSidebarNavigation.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(src: str, export_name: str) -> str:
    start = src.index(f"export const {export_name}")
    try:
        end = src.index("\nexport const ", start + 1)
    except ValueError:
        end = len(src)
    return src[start:end]


def test_bn13b_artifacts_exist():
    files = [README, ROLE_NAV]
    for path in files:
        assert path.exists(), str(path)
        assert path.stat().st_size > 500, str(path)


def test_sidebar_consumes_role_navigation_source_of_truth():
    sidebar = _read(SIDEBAR)
    navigation = _read(SIDEBAR_NAV)

    assert 'import { ESTIMATE_REVIEWS_ITEM, useSidebarNavigation } from "./useSidebarNavigation"' in sidebar
    assert "const navigation = useSidebarNavigation(user, pathname)" in sidebar
    assert "<SidebarView navigation={navigation}" in sidebar
    assert 'import { getRoleNavigation } from "../lib/roleNavigation"' in navigation
    assert "const navSections = user ? getRoleNavigation(user) : []" in navigation
    assert "withArrivals(navSections, arrivals)" in navigation
    assert 'key={`${sec.label}:${item.label}:${item.to}`}' in sidebar
    for source in (sidebar, navigation):
        assert "NAV_SECTIONS" not in source
        assert "ROLE_GROUPS" not in source


def test_platform_navigation_stays_in_admin_portal_lane():
    src = _read(ROLE_NAV)
    platform = _section(src, "PLATFORM_NAVIGATION")

    assert '"/admin/portal/dashboard"' in platform
    assert '"Admin Portal"' in platform
    assert '"/admin/portal/users"' in platform
    assert '"/dashboard"' not in platform
    assert '"Barn Setup"' not in platform


def test_facility_admin_navigation_has_setup_and_business_tools():
    src = _read(ROLE_NAV)
    facility_admin = _section(src, "FACILITY_ADMIN_NAVIGATION")

    for text in [
        '"Setup"',
        '"Horses"',
        '"Owners"',
        '"Riders"',
        '"Staff"',
        '"Billing"',
        '"Forms & Signatures"',
        '"Reports & Downloads"',
        '"Facility Settings"',
    ]:
        assert text in facility_admin
    # Setup lives at SETUP_ROUTE (/setup/facility, lib/roleLanding.js); the
    # legacy /onboarding path only redirects there.
    assert 'item(SETUP_ROUTE, "Setup"' in facility_admin
    assert '"/onboarding"' not in facility_admin
    assert '"/admin/portal' not in facility_admin


def test_barn_owner_navigation_avoids_currently_forbidden_admin_routes():
    src = _read(ROLE_NAV)
    barn_owner = _section(src, "BARN_OWNER_NAVIGATION")

    for text in ['"Setup"', '"Horses"', '"Owners"', '"Riders"', '"Today\'s Tasks"', '"Messages"', '"Settings"']:
        assert text in barn_owner

    # QR-001 now gives My Profile its own /profile destination in the shared
    # profile menu. The existing /settings route must describe preferences.
    assert 'item("/settings", "Settings", "settings")' in barn_owner
    assert 'item("/settings", "Profile"' not in barn_owner

    # Item2 exposes the already-authorized management Reports route. It does
    # not grant the barn owner platform-admin or other staff-only routes.
    assert 'item("/reports", "Reports & Downloads", "reports")' in barn_owner
    app = _read(FRONTEND / "App.js")
    assert '<Route path="/reports" element={permit(<Reports />, ROLE_GROUPS.admin)} />' in app
    permissions = _read(FRONTEND / "lib" / "permissions.js")
    assert 'export const ADMIN_ROLES = ["admin", "barn_owner", "barn_manager"]' in permissions

    # FF-19-R009 (31 Oct): the arena schedule is the barn owner's own, like the facility board, so it is
    # linked here and its route admits barn owners (no dead link).
    assert 'item("/arena-schedule", "Barn Calendar", "calendar")' in barn_owner
    assert '<Route path="/arena-schedule" element={permit(<ArenaSchedule />, ROLE_GROUPS.arenaSchedule)} />' in app
    assert 'arenaSchedule: [...STAFF_ROLES, ...OWNER_ROLES, "barn_owner"]' in permissions

    # FF-25-R009 (1 Nov): so is the barn's equipment, which the operations route group left out.
    assert 'item("/equipment", "Equipment", "facility")' in barn_owner
    assert '<Route path="/equipment" element={permit(<Equipment />, ROLE_GROUPS.equipment)} />' in app
    assert 'equipment: [...STAFF_ROLES, "barn_owner"]' in permissions

    forbidden = [
        '"/staff"',
        '"/billing"',
        '"/admin',
        '"Staff"',
        '"Billing"',
        '"Facility Settings"',
    ]
    for text in forbidden:
        assert text not in barn_owner


def test_a_barn_manager_can_reach_the_documents_the_backend_lets_them_manage():
    # FF-30-R012: the route and DOCUMENT_MANAGER_ROLES admit a manager, and only the menu was missing.
    src = _read(ROLE_NAV)
    assert 'item("/forms-signatures", "Forms & Signatures", "documents")' in _section(src, "MANAGER_NAVIGATION")
    backend = (ROOT / "backend" / "routes" / "document_signatures.py").read_text(encoding="utf-8")
    assert "DOCUMENT_MANAGER_ROLES = barn_scope.BARN_MANAGEMENT_ROLES" in backend
    assert '<Route path="/forms-signatures" element={permit(<FormsSignatures />, ROLE_GROUPS.documents)} />' in _read(FRONTEND / "App.js")
    assert 'documents: [...STAFF_ROLES, "barn_owner"]' in _read(FRONTEND / "lib" / "permissions.js")


def test_a_barn_owner_runs_documents_too():
    # The V4 navigation kept this link from a barn owner beside /staff and /billing, with no decision behind it. A facility
    # owner is management (FD-2026-10-02-43), so they get the menu entry, the route and the backend's role list.
    assert 'item("/forms-signatures", "Forms & Signatures", "documents")' in _section(_read(ROLE_NAV), "BARN_OWNER_NAVIGATION")


def test_trainer_navigation_avoids_admin_only_routes():
    src = _read(ROLE_NAV)
    trainer = _section(src, "TRAINER_NAVIGATION")

    for text in ['"Today\'s Tasks"', '"Horses"', '"Barn Calendar"', '"Pending Owner Updates"', '"Messages"', '"Settings"']:
        assert text in trainer

    # /advanced-reports now redirects to /reports, which is the barn-management
    # reports page (barn:manage); trainers cannot open it, so the trainer menu
    # carries no Reports item until a trainer reports surface exists.
    assert '"/advanced-reports"' not in trainer
    assert '"Reports & Downloads"' not in trainer
    forbidden = [
        '"/staff"',
        '"/reports"',
        '"/billing"',
        '"/admin',
        '"Staff"',
        '"Billing"',
    ]
    for text in forbidden:
        assert text not in trainer


def test_incidents_is_in_every_menu_whose_role_the_route_admits():
    # Reliability's staging smoke (1 Nov): /incidents had no menu entry. The route admits CARE_WORKFLOW_ROLES and
    # the API reads the barn's incidents for barn staff (an owner reads only their own, from their horse's page),
    # so the item goes on exactly those roles' menus, with no route or API widened.
    src = _read(ROLE_NAV)
    for name in ("FACILITY_ADMIN_NAVIGATION", "MANAGER_NAVIGATION", "TRAINER_NAVIGATION", "BARN_OWNER_NAVIGATION",
                 "STAFF_NAVIGATION"):
        assert 'item("/incidents", "Incidents", "shield")' in _section(src, name)
    for name in ("OWNER_NAVIGATION", "INDIVIDUAL_OWNER_NAVIGATION", "GUARDIAN_NAVIGATION", "RIDER_NAVIGATION",
                 "SERVICE_PROVIDER_NAVIGATION", "PLATFORM_NAVIGATION"):
        assert '"/incidents"' not in _section(src, name)
    app = _read(FRONTEND / "App.js")
    assert '<Route path="/incidents" element={permit(<Incidents />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />' in app
    permissions = _read(FRONTEND / "lib" / "permissions.js")
    assert ('export const CARE_WORKFLOW_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", '
            '"working_student"]') in permissions


def test_staff_navigation_excludes_admin_and_financial_surfaces():
    src = _read(ROLE_NAV)
    staff = _section(src, "STAFF_NAVIGATION")

    for text in ['"Today"', '"My Tasks"', '"Horse Checks"', '"Horse List"', '"Facility Checks"', '"Shift Notes"']:
        assert text in staff

    forbidden = [
        '"Billing"',
        '"Setup"',
        '"Staff"',
        '"Facility Settings"',
        '"/billing"',
        '"/onboarding"',
        '"/admin',
        '"Audit Log"',
        '"Integrations"',
    ]
    for text in forbidden:
        assert text not in staff


def test_owner_navigation_is_horse_first_with_current_purpose_paths():
    src = _read(ROLE_NAV)
    owner = _section(src, "OWNER_NAVIGATION")
    individual_owner = _section(src, "INDIVIDUAL_OWNER_NAVIGATION")

    # A barn-affiliated owner sees the barn's "Billing" (invoices); a
    # standalone individual owner pays EquineSync directly, so their item is
    # "My Membership" at the subscription page (Phase 15.C).
    assert '"Billing"' in owner
    assert 'item("/billing/subscription", "My Membership"' in individual_owner
    for section in [owner, individual_owner]:
        assert section.index('"My Horse"') < section.index('"Daily Care"')
        assert '"Requests"' in section
        for purpose, label in [("training", "Training Notes"), ("health", "Health"), ("requests", "Requests")]:
            assert f'item("/my-horses/{purpose}", "{label}"' in section
            assert f'item(dashboardFor("owner"), "{label}"' not in section
        assert '"/billing"' not in section
        assert '"/admin' not in section
        assert '"/staff"' not in section
        assert '"Barn Setup"' not in section
        assert '"Audit Log"' not in section


def test_guardian_and_rider_navigation_do_not_point_to_legacy_lesson_or_admin_pages():
    src = _read(ROLE_NAV)
    guardian = _section(src, "GUARDIAN_NAVIGATION")
    rider = _section(src, "RIDER_NAVIGATION")

    assert '"Rider Overview"' in guardian
    assert '"Lessons"' in rider
    assert '"Progress Notes"' in rider
    assert '"Emergency Info"' in guardian

    for section in [guardian, rider]:
        assert 'dashboardFor("guardian")' in section or 'dashboardFor("rider")' in section
        assert '"/lessons"' not in section
        assert '"/billing"' not in section
        assert '"/admin' not in section
        assert '"/onboarding"' not in section
        assert '"/staff"' not in section


def test_role_resolver_maps_each_locked_profile_to_expected_menu():
    src = _read(ROLE_NAV)

    assert 'if (role === "admin") return FACILITY_ADMIN_NAVIGATION' in src
    assert 'if (role === "barn_owner") return BARN_OWNER_NAVIGATION' in src
    assert 'if (role === "barn_manager") return MANAGER_NAVIGATION' in src
    assert 'if (role === "trainer") return TRAINER_NAVIGATION' in src
    assert 'if (role === "groom" || role === "working_student") return STAFF_NAVIGATION' in src
    assert 'if (role === "parent") return GUARDIAN_NAVIGATION' in src
    assert 'if (role === "rider") return RIDER_NAVIGATION' in src
    assert 'if (role === "horse_owner")' in src
    assert "isIndividualOwnerNavigation(user)" in src


def test_bn13b_readme_declares_navigation_only_scope():
    text = _read(README)

    assert "navigation-only" in text
    assert "No backend route" in text
    assert "No permission" in text
    assert "No new product workflow" in text
    assert "BN13C" in text
