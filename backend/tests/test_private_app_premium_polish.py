"""Private-app premium polish regression checks.

These source checks keep the PP-1/PP-2 pass focused on user-visible polish:
role dashboards should read like product surfaces, support inputs should remain
legible on light cards, and gated owner routing must stay gated.
"""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"
TAILWIND = ROOT / "frontend" / "tailwind.config.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_owner_dashboard_uses_premium_pending_connection_copy_without_route():
    src = _read(FRONTEND / "features" / "dashboards" / "PersonalDashboard.jsx")

    # Keep truthful current-care copy and the private create/join fallback.
    # The earlier disabled placeholder is no longer the owner experience.
    assert 'primary: { label: "View my horses", to: "/my-horses" }' in src
    assert "Choose a linked horse to view the care information currently available to your account." in src
    assert "const primary = needsBarnAccess(user)" in src
    assert '? { label: "Create a barn or join one", to: BARN_ACCESS_ROUTE }' in src
    assert ": config.primary;" in src
    landing = _read(FRONTEND / "lib" / "roleLanding.js")
    assert 'needsBarnAccess = (user) => user?.workspace === "private"' in landing
    assert "Owner Portal Pending" not in src
    assert 'to: "/owner-portal"' not in src
    assert "Open Owner Portal" not in src


def test_private_dashboard_empty_states_are_role_specific_not_placeholder_notes():
    sources = [
        _read(FRONTEND / "features" / "dashboards" / "TrainerDashboard.jsx"),
        _read(FRONTEND / "features" / "dashboards" / "ServiceProviderDashboard.jsx"),
        _read(FRONTEND / "components" / "today" / "TodayGroup.jsx"),
    ]
    text = "\n".join(sources)

    for expected in [
        "Lessons assigned to you will appear here with rider, horse, time, and focus notes.",
        "Active horse goals and progression plans will appear here once assigned.",
        "Horses you are given access to will appear here, with only the records shared with you.",
        "Visit notes you author will appear here, for you and everyone the horse's records are shared with.",
        "No tasks in this group right now.",
    ]:
        assert expected in text

    for drift in [
        "No trainer-linked lessons scheduled.",
        "No trainer-linked training logs yet.",
        "No grant-scoped vet records yet.",
        "Nothing here. A quiet stretch.",
    ]:
        assert drift not in text


def test_support_form_uses_light_legible_private_app_fields():
    src = _read(FRONTEND / "pages" / "Support.jsx")

    assert "const fieldClass =" in src
    assert "bg-equine-surface" in src
    assert "text-equine-ink" in src
    assert "placeholder:text-equine-inkMuted" in src     # inkSoft measured under 3:1 (colour rule, 7 Nov 2026)
    assert "equine-cloud" not in src                       # an undefined token: it emitted no CSS
    assert "bg-equine-navy/50" not in src
    assert "placeholder:text-equine-platinum/35" not in src


def test_approved_polish_tokens_are_defined_and_mapped():
    tailwind = _read(TAILWIND)
    primitives = _read(FRONTEND / "components" / "Primitives.jsx")

    for token in ["ice:", "lilac:", "lavender:"]:
        assert token in tailwind

    # The colour rule (founder, 7 Nov 2026) supersedes the PP-1/PP-2 accent colours: a Stat value is text, so every
    # accent maps to ink, and only `clay` keeps a colour, for counts that need attention.
    stat = primitives.split("export const Stat", 1)[1]
    body = stat.split("const colors = {", 1)[1].split("};", 1)[0]
    entries = re.findall(r"""["']?(\w+)["']?\s*:\s*["'`]([^"'`]*)["'`]""", body)
    # Every key the map has must be one the parser read, so an entry written another way can't slip past.
    assert len(re.findall(r"""["']?\w+["']?\s*:""", body)) == len(entries), body
    accents = dict(entries)
    assert {"ice", "lilac", "sage", "amber", "brass", "steel", "clay", "ivory", "neutral"} <= set(accents)
    assert accents["clay"] == "text-equine-clay"
    assert all(value in {"text-equine-ink", "text-equine-clay"} for value in accents.values()), accents


def test_sample_state_seeders_use_premium_display_names():
    script_text = "\n".join(
        _read(ROOT / path)
        for path in [
            "backend/scripts/seed_bn12_uat_accounts.py",
            "backend/scripts/seed_bn13_role_smoke_accounts.py",
            "backend/scripts/seed_local_demo_test_accounts.py",
            "backend/scripts/seed_demo_account.py",
        ]
    )

    for expected in [
        "EquineSync Pilot Stable",
        "Platform Admin",
        "Horse Owner",
        "Individual Owner",
        "Service Provider",
        "Care Partner",
        "Pilot Client",
        "Secondary Owner",
        "Valencia",
    ]:
        assert expected in script_text

    for drift in [
        '"BN12 UAT Facility"',
        '"UAT Horse Owner"',
        '"UAT Service Provider"',
        '"Local Demo Barn"',
        '"Demo Client"',
        '"Demo Owner"',
        '"Demo Owner 2"',
        '"Demo Provider Horse"',
    ]:
        assert drift not in script_text
