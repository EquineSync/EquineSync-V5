"""Copy guardrails for the public landing page.

Rewritten 11 Nov 2026 with the page itself. The founder's direction that day:
the landing page leads with the product and its features, states what the
company stands for (the horse first, owners and barns reading the same record,
the horse's story kept intact, built for real barn life; since 20 Dec 2026 the
six pillars of the approved positioning), shows the product
working, and tells the founder's story on its own page. Marketing copy is written against the build plan, on the assumption
that everything in it is available.

The founder's story was approved on 14 Dec 2026 and has its own page; a test
below checks that the page exists and is linked.

What stays guarded, as before: the horse ledger and horse passport are named;
the sign-up boundary is stated exactly; no line claims a gated capability "is
live"; and no compliance claim appears.
"""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"
LANDING = SRC / "pages" / "Landing.jsx"
SITE_PAGES = SRC / "pages" / "SitePages.jsx"
OUR_STORY = SRC / "pages" / "OurStory.jsx"
SECTIONS = SRC / "components" / "landing" / "LandingSections.jsx"
CONTENT = SRC / "lib" / "landingContent.js"
APP = SRC / "App.js"
# The role switcher and the role pages (/for/<role>), founder 21 Nov 2026.
ROLE_CONTENT = SRC / "lib" / "roleShowcaseContent.js"
ROLE_SHOWCASE = SRC / "components" / "landing" / "RoleShowcase.jsx"
ROLE_PAGE = SRC / "pages" / "RolePage.jsx"
# What each capture is said to show, read by anyone who cannot see it.
ROLE_CAPTURES = SRC / "components" / "landing" / "roleCaptures.js"
SIGNUP_PROFILE_TYPES = ROOT / "backend" / "core" / "signup_profile_types.py"


def _rendered(path: Path) -> str:
    """One file's copy as a reader sees it, with JSX markup collapsed away.

    FD-2026-10-31-01 gives each headline one accent phrase in its own <em>,
    which splits a sentence across tags in the source without changing a word
    of what renders. Matching raw source would make this guardrail fail on
    presentation rather than on copy. Tags and JSX whitespace expressions
    therefore collapse to a single space - a space, not nothing, so that
    neighbouring elements cannot be run together into a phrase no reader sees.
    """
    raw = path.read_text(encoding="utf-8")
    return " ".join(re.sub(r"<[^>]*>", " ", raw.replace('{" "}', " ")).split())


PUBLIC_PAGES = (LANDING, SITE_PAGES, OUR_STORY, SECTIONS, CONTENT, ROLE_CONTENT, ROLE_SHOWCASE, ROLE_PAGE, ROLE_CAPTURES)


def _public_copy() -> str:
    return " ".join(_rendered(path) for path in PUBLIC_PAGES)


def test_landing_hero_leads_with_the_product_and_names_the_ledger_and_passport():
    hero = _rendered(LANDING)

    for phrase in [
        "Everyone who cares for your horse, on the same page",
        "EquineSync puts the horse first.",
        # The positioning, founder 20 Dec 2026 (positioning-outline.md).
        "The operating system for the life of a horse.",
        "into one place, shared by everyone in the horse's circle",
        "horse ledger and horse passport",
        "a barn aisle with no signal",
    ]:
        assert phrase in hero

    # The hero shows the product and lists what is inside it.
    raw = LANDING.read_text(encoding="utf-8")
    assert "HERO_CAPTURE" in raw and "PhoneFrame" in raw
    assert "HERO_FEATURES.map" in raw


def test_landing_states_the_six_pillars():
    # Founder, 20 Dec 2026: six pillars (Continuity, Clarity, Trust, Built for
    # the Barn, Respect, Growth) take in the four aims of 11 Nov.
    text = _public_copy()

    for phrase in [
        "The horse comes first, and so do the people.",
        "Owners and barns read the same record.",
        "The horse's story stays intact.",
        "Built for real barn life.",
        "Everyone knows what matters today.",
        "From one horse to a whole business.",
        # The line the passport message has carried since it was first written.
        "the next owner is not starting from a blank page",
        "A horse ledger and horse passport that stay current",
    ]:
        assert phrase in text


def test_product_captures_say_their_data_is_a_sample():
    # FF-45-R004: a demonstration says plainly that what it shows is synthetic.
    assert "Sample barn." in _rendered(LANDING)
    assert "showing a sample barn. The people and horses are not real." in _rendered(CONTENT)
    assert "SHOWCASE_NOTE" in SECTIONS.read_text(encoding="utf-8")


def test_founder_story_has_its_own_page_and_the_site_links_to_it():
    # Founder, 14 Dec 2026: the story text was approved ("Yes, approve it"),
    # which lifts the 14 Nov hold. It lives on its own page, and the public
    # site's header, footer and home page link to that page rather than to a
    # section of the home page (founder, the same day: "links open to separate
    # pages even if the information is repeated").
    app = APP.read_text(encoding="utf-8")
    assert '<Route path="/our-story" element={isNativeShell() ? <Navigate to="/login" replace /> : <OurStory />} />' in app
    story_page = SRC / "pages" / "OurStory.jsx"
    assert story_page.exists()
    assert "FOUNDER_STORY.paragraphs.map" in story_page.read_text(encoding="utf-8")
    landing = LANDING.read_text(encoding="utf-8")
    assert '{ to: "/our-story", label: "Our story", testId: "nav-our-story" }' in landing
    assert 'to="/our-story"' in landing
    content = CONTENT.read_text(encoding="utf-8")
    # The approved text opens and closes as the founder approved it.
    assert "It started with me standing in the barn aisle, looking at Valencia" in content
    assert "should be on the same page as the people who love them." in content


def test_public_site_links_open_pages_not_sections_of_the_home_page():
    # Founder, 14 Dec 2026: a click should open a fresh page, not scroll the
    # home page down. The header's page links and the hero's buttons are routes.
    landing = LANDING.read_text(encoding="utf-8")
    for route in ["/how-it-works", "/our-story", "/pricing", "/join"]:
        assert f'path="{route}"' in APP.read_text(encoding="utf-8"), route
        assert f'"{route}"' in landing, route
    assert 'href="#see-it-work"' not in landing and 'href="#pricing"' not in landing
    assert 'to="/#pricing"' not in ROLE_PAGE.read_text(encoding="utf-8")


def test_role_pages_say_their_data_is_a_sample_and_stay_out_of_the_native_shell():
    # FF-45-R004 again, for the role switcher and the role pages: every capture
    # is a sample barn, and the pages say so where the captures are.
    assert "showing a sample barn. The people and horses are not real." in _rendered(ROLE_CONTENT)
    assert "ROLE_SAMPLE_NOTE" in ROLE_PAGE.read_text(encoding="utf-8")
    assert 'caption="Sample barn."' in ROLE_SHOWCASE.read_text(encoding="utf-8")
    # A role page's hero capture carries its own caption, which still ends by
    # saying it is a sample barn; with none, the caption is exactly that.
    assert 'caption={page.captureCaption || "Sample barn."}' in ROLE_PAGE.read_text(encoding="utf-8")
    captions = re.findall(r'captureCaption: "([^"]+)"', ROLE_CONTENT.read_text(encoding="utf-8"))
    assert captions
    for caption in captions:
        assert caption.endswith("Sample barn."), caption
    # Marketing pages, like "/": the native shell opens sign-in instead.
    assert (
        '<Route path="/for/:role" element={isNativeShell() ? <Navigate to="/login" replace /> : <RolePage />} />'
        in APP.read_text(encoding="utf-8")
    )


def test_role_switcher_follows_the_showcase_on_the_landing_page():
    # Founder, 21 Nov 2026: the tabs sit straight after "See it work", where a
    # reader who has just seen the product working looks for their own part.
    assert "<LandingShowcase />\n      <RoleSwitcher />" in LANDING.read_text(encoding="utf-8")


def test_role_pages_join_through_the_same_signup_paths_as_the_landing_page():
    # FD-2026-09-09-30: a role link opens the first profile type that creates
    # the role. The four the landing page already uses must be the role pages'
    # links too, so the two cannot drift apart.
    landing = LANDING.read_text(encoding="utf-8")
    roles = ROLE_CONTENT.read_text(encoding="utf-8")
    landing_paths = re.findall(r'"(/signup\?profile_type=[a-z_]+&role=[a-z_]+)"', landing)
    assert len(set(landing_paths)) == 4
    for path in set(landing_paths):
        assert f'signup: "{path}"' in roles, path
    # Every sign-up link on the role pages names a profile type that exists,
    # with the role that profile type creates.
    profile_types = SIGNUP_PROFILE_TYPES.read_text(encoding="utf-8")
    for profile_type, role in re.findall(r'signup: "/signup\?profile_type=([a-z_]+)&role=([a-z_]+)"', roles):
        assert re.search(rf'"{profile_type}",\s*"[^"]+",\s*"{role}"', profile_types), (profile_type, role)


def test_landing_keeps_the_signup_boundary():
    text = _rendered(LANDING)

    # FD-2026-09-09-30 (#81): public sign-up covers the thirteen profile types;
    # only staff stay invitation-based.
    for phrase in [
        "Public signup supports owners, trainers, facility owners and managers, service providers, "
        "riders over 18, parents and guardians, and prospective owners.",
        "Staff accounts remain invitation-based.",
    ]:
        assert phrase in text
    # The lead, 21 Nov 2026: the heading above that paragraph carries no count. "Four public paths" stopped
    # holding once the role switcher offered five "Join as" links; the paragraph lists who can sign up.
    assert "Public sign-up for every role. Barn staff join by invitation." in text
    assert "Four public paths" not in text


def test_public_copy_makes_no_liveness_or_compliance_claim():
    text = _public_copy()

    forbidden_claims = [
        "passport transfer is live",
        "buyer transfer is live",
        "ownership transfer is live",
        "records export is live",
        "provider access is live",
        "payments are live",
        "signatures are live",
        "multi-facility switching is live",
        # A compliance claim, not a feature: the 11 Nov direction does not cover it.
        "certified",
        "HIPAA",
        "guarantee",
    ]
    # Compared without case, so "Certified" or "Guaranteed" cannot slip through.
    lowered = text.lower()
    for phrase in forbidden_claims:
        assert phrase.lower() not in lowered
