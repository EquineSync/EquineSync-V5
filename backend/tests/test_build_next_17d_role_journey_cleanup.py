"""Build-Next-17D - targeted role journey cleanup guards.

BN17D is a narrow cleanup phase for the findings recorded by BN17C. These
tests intentionally stay source-level: they prove direct legacy product routes
are no longer plain authenticated routes, unsafe role nav no longer links into
operational messaging, and launch-hostile copy has been removed.
"""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"
REPORT = ROOT / "docs" / "role-intake" / "build_next_17d_role_journey_cleanup_evidence.md"
README = ROOT / "docs" / "role-intake" / "BUILD_NEXT_17D_ROLE_JOURNEY_CLEANUP_README.md"


def _read(path: Path) -> str:
    return path.read_text()


def _section(src: str, export_name: str) -> str:
    start = src.index(f"export const {export_name}")
    next_export = src.find("\nexport const ", start + 1)
    return src[start:] if next_export == -1 else src[start:next_export]


def test_bn17d_direct_legacy_product_routes_are_role_gated():
    app = _read(FRONTEND / "App.js")

    expected = {
        "/today": ("Today", "barnOperations"),
        "/horses": ("Horses", "horseDirectory"),
        "/horses/:id": ("HorseProfile", "horseDirectory"),
        "/riders": ("Riders", "facilityDirectory"),
        # The lead, 15 Nov 2026: the Owners page admits the roles the server lets manage owner records.
        "/owners": ("Owners", "ownerDirectory"),
        "/lessons": ("Lessons", "trainingWorkflow"),
        "/training": ("Training", "trainingWorkflow"),
        "/health": ("Health", "careWorkflow"),
        "/stall-rest": ("Rehab", "careWorkflow"),
        "/medications": ("Medications", "careWorkflow"),
        "/turnout": ("Turnout", "careWorkflow"),
        "/feed": ("Feed", "careWorkflow"),
        "/inventory": ("Inventory", "inventoryWorkflow"),
        "/billing/success": ("SubscriptionSuccess", "checkoutReturn"),
        "/incidents": ("Incidents", "careWorkflow"),
        "/settings": ("Settings", "accountSettings"),
    }

    assert "const BN17D_DIRECT_ROUTE_ROLES" in app
    for path, (component, role_key) in expected.items():
        gated = f'path="{path}" element={{permit(<{component} />, BN17D_DIRECT_ROUTE_ROLES.{role_key})}}'
        plain = f'path="{path}" element={{<{component} />}}'
        assert gated in app
        assert plain not in app


def test_messaging_entry_separates_accepted_participants_from_operational_composer():
    nav = _read(FRONTEND / "lib" / "roleNavigation.js")

    # QR099 participant Inbox is now a separate page, not an operational
    # composer grant. Actual role dispatch is exercised by MessagingEntry tests.
    app = _read(FRONTEND / "App.js")
    entry = _read(FRONTEND / "pages" / "MessagingEntry.jsx")
    assert 'path="/messaging" element={<MessagingEntry />}' in app
    assert 'PARTICIPANT_MESSAGING_ROLES.includes(user?.role)' in entry
    assert 'OPERATIONAL_MESSAGING_ROLES.includes(user?.role)' in entry
    assert 'return <ParticipantInbox view={view} />' in entry
    assert 'return <Messaging view={view} />' in entry
    assert 'return <Forbidden />' in entry
    for export_name in ["OWNER_NAVIGATION", "INDIVIDUAL_OWNER_NAVIGATION", "GUARDIAN_NAVIGATION", "RIDER_NAVIGATION"]:
        assert 'item("/messaging", "Messages", "messages")' in _section(nav, export_name)
    for export_name in ["SERVICE_PROVIDER_NAVIGATION", "DEFAULT_NAVIGATION"]:
        assert 'item("/messaging", "Messages", "messages")' not in _section(nav, export_name)

    assert 'items: [item("/admin/portal/settings", "Profile", "settings")]' in _section(nav, "PLATFORM_NAVIGATION")
    assert 'item("/messaging", "Messages", "messages")' in _section(nav, "FACILITY_ADMIN_NAVIGATION")
    assert 'item("/messaging", "Messages", "messages")' in _section(nav, "MANAGER_NAVIGATION")
    assert 'item("/messaging", "Messages", "messages")' in _section(nav, "TRAINER_NAVIGATION")
    assert 'item("/messaging", "Messages", "messages")' in _section(nav, "STAFF_NAVIGATION")


def test_personal_invoice_receipts_use_authenticated_scope_instead_of_static_role_grants():
    app = _read(FRONTEND / "App.js")
    # The signed-in shell, behind the payment gate since 10 Nov 2026 (components/PaymentGate.jsx).
    authenticated_shell = app.index('<Route element={<Protected><PaymentGate><AppShell /></PaymentGate></Protected>}>')
    for path, kind in [("/billing/invoices/:invoiceId", "barn"), ("/billing/provider-invoices/:invoiceId", "provider")]:
        receipt = f'<Route path="{path}" element={{<InvoicePaymentReturn kind="{kind}" />}} />'
        assert app.index(receipt) > authenticated_shell
        assert f'permit(<InvoicePaymentReturn kind="{kind}" />' not in app
    component = _read(FRONTEND / "pages" / "InvoicePaymentReturn.jsx")
    assert '"/billing/my-invoices"' in component
    assert '"/billing/my-provider-invoices"' in component
    assert 'isMinorAccount(user)' in component
    assert 'to="/my-bills"' in component


def test_bn17d_production_copy_cleanup_removes_flagged_strings():
    sources = [
        FRONTEND / "components" / "onboarding" / "StaffStep.jsx",
        FRONTEND / "components" / "NotificationPrefsCard.jsx",
        FRONTEND / "pages" / "admin" / "AdminTopbar.jsx",
        FRONTEND / "pages" / "FeatureWorkspace.jsx",
        FRONTEND / "pages" / "FormsSignatures.jsx",
    ]
    combined = "\n".join(_read(path) for path in sources)

    for forbidden in [
        "Email delivery is in dev mode",
        "backend/.env",
        "magic link",
        "push is coming soon",
        "coming in Admin-2",
        "workflow shell",
        "Live envelope sending remains gated",
        "later phase",
    ]:
        assert forbidden not in combined

    assert "Invite link available" in combined
    assert "Email delivery is not available for this invite." in combined
    assert "Additional delivery channels appear here after they are configured." in combined
    assert "Envelope sending appears only after the signature provider is enabled for this account." in combined


def test_bn17d_evidence_and_readme_record_non_expansionary_scope():
    report = _read(REPORT)
    readme = _read(README)

    for src in [report, readme]:
        assert "BN17D-ROUTE-1" in src
        assert "BN17D-COPY-1" in src
        assert "BN17D-FEATURE-1" in src
        assert "No backend route/schema/auth/permission/privacy changes." in src
        assert "No new product behavior." in src
        assert "BN18A" in src


def test_the_owners_page_admits_every_role_that_manages_owner_records():
    """The lead, 15 Nov 2026: the server lets barn management (core/barn_scope.BARN_MANAGEMENT_ROLES) list, add and invite
    owner records, so the page, its route and the manager's menu do too. /riders stays on facilityDirectory."""
    from core import barn_scope
    app = _read(FRONTEND / "App.js")
    line = next(l for l in app.splitlines() if l.strip().startswith("ownerDirectory:"))
    roles = set(re.findall(r'"([a-z_]+)"', line))
    assert roles == set(barn_scope.BARN_MANAGEMENT_ROLES)
    assert 'facilityDirectory: ["admin", "barn_owner"]' in app
    nav = _read(FRONTEND / "lib" / "roleNavigation.js")
    assert 'item("/owners", "Owners", "users")' in _section(nav, "MANAGER_NAVIGATION")
