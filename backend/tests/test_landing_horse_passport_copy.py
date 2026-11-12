"""Copy guardrails for the public landing page and the founder's story.

Rewritten 11 Nov 2026 with the page itself. The founder's direction that day:
the landing page leads with the product and its features, states what the
company stands for (the horse first, owners and barns reading the same record,
the horse's story kept intact, built for real barn life), shows the product
working, and tells the founder's story on its own page. Marketing copy is
written against the build plan, on the assumption that everything in it is
available.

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
STORY = SRC / "pages" / "OurStory.jsx"
SECTIONS = SRC / "components" / "landing" / "LandingSections.jsx"
CONTENT = SRC / "lib" / "landingContent.js"
APP = SRC / "App.js"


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


def _public_copy() -> str:
    return " ".join(_rendered(path) for path in (LANDING, SECTIONS, CONTENT, STORY))


def test_landing_hero_leads_with_the_product_and_names_the_ledger_and_passport():
    hero = _rendered(LANDING)

    for phrase in [
        "Everyone who cares for your horse, on the same page",
        "EquineSync puts the horse first.",
        "one shared record of what was planned, what was done and what changed",
        "horse ledger and horse passport",
        "a barn aisle with no signal",
    ]:
        assert phrase in hero

    # The hero shows the product and lists what is inside it.
    raw = LANDING.read_text(encoding="utf-8")
    assert "HERO_CAPTURE" in raw and "PhoneFrame" in raw
    assert "HERO_FEATURES.map" in raw


def test_landing_states_the_four_principles():
    text = _public_copy()

    for phrase in [
        "The horse comes first.",
        "Owners and barns read the same record.",
        "The horse's story stays intact.",
        "Built for real barn life.",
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


def test_founder_story_has_its_own_page_and_keeps_to_the_facts_given():
    assert '<Route path="/our-story" element={<OurStory />} />' in APP.read_text(encoding="utf-8")
    assert 'to="/our-story"' in LANDING.read_text(encoding="utf-8")

    story = _rendered(CONTENT)
    for phrase in [
        "sight unseen",
        "Neither turned out to be the horse that had been described to us.",
        "an off-the-track Thoroughbred who had earned six figures racing",
        "arrived with a Coggins and a travel approval. Nothing else.",
        "We reconstructed their training.",
        "Today all three are ridden daily, by me, by my daughter or by our trainer.",
        "That experience is why I built EquineSync.",
    ]:
        assert phrase in story

    # The independent review of 571868ed found wording that went past what the
    # founder said. None of it may come back: no "first", no claim about other
    # owners, no span of years, no invented scene or document count.
    for invented in [
        "our first two horses",
        "Plenty of horse owners",
        "not an unusual story",
        "years of careful",
        "two pieces of paper",
        "No feed chart",
        "That knowledge existed",
        "barn aisle",
        "questions nobody could answer",
    ]:
        assert invented not in story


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
