"""Landing page guardrail for the horse ledger/passport hero message."""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LANDING = ROOT / "frontend" / "src" / "pages" / "Landing.jsx"


def _rendered_copy() -> str:
    """The landing copy as a reader sees it, with JSX markup collapsed away.

    FD-2026-10-31-01 gives each headline one accent phrase in its own <em>,
    which splits a sentence across tags in the source without changing a word
    of what renders: "lifetime record for modern horse care" is one sentence on
    the page but three fragments in the file. Matching raw source would make
    this guardrail fail on presentation rather than on copy. Tags and JSX
    whitespace expressions therefore collapse to a single space - a space, not
    nothing, so that neighbouring elements cannot be run together into a phrase
    no reader ever sees.
    """
    raw = LANDING.read_text(encoding="utf-8")
    return " ".join(re.sub(r"<[^>]*>", " ", raw.replace('{" "}', " ")).split())


def test_landing_names_horse_ledger_and_passport_as_hero_item():
    text = _rendered_copy()

    for phrase in [
        "horse ledger and horse passport",
        "lifetime record for modern horse care",
        "Horse Ledger & Passport",
        "lifelong care history",
        "the next owner is not starting from a blank page",
        "future owners are not forced to rebuild health, training, provider, and document context from a blank page",
    ]:
        assert phrase in text


def test_landing_keeps_passport_message_inside_existing_signup_boundaries():
    text = _rendered_copy()

    # FD-2026-09-09-30 (#81): public sign-up covers the thirteen profile types;
    # only staff stay invitation-based.
    for phrase in [
        "Public signup supports owners, trainers, facility owners and managers, service providers, "
        "riders over 18, parents and guardians, and prospective owners.",
        "Staff accounts remain invitation-based.",
    ]:
        assert phrase in text

    forbidden_claims = [
        "passport transfer is live",
        "buyer transfer is live",
        "ownership transfer is live",
        "records export is live",
        "provider access is live",
        "payments are live",
        "signatures are live",
        "multi-facility switching is live",
    ]
    for phrase in forbidden_claims:
        assert phrase not in text
