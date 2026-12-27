"""Terms of Service and Privacy Policy pages with versioned consent links.

The sign-up consent checkboxes (FD-06) link to public /terms and /privacy
pages; the version each page shows is the version core/signup_requirements.py
records on the account at sign-up, so the two are pinned to each other. The
pages show no draft notice (since version 2026-12-27).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import signup_requirements as rules  # noqa: E402
from core import terms_prompt  # noqa: E402

FRONTEND = ROOT / "frontend" / "src"
VERSIONS = FRONTEND / "lib" / "legalVersions.js"
PAGE = FRONTEND / "pages" / "LegalPage.jsx"
SIGNUP = FRONTEND / "pages" / "Signup.jsx"
APP = FRONTEND / "App.js"
DOC = ROOT / "docs" / "LEGAL_PAGES.md"


def _js_const(name: str) -> str:
    src = VERSIONS.read_text(encoding="utf-8")
    match = re.search(rf'export const {name} = "([^"]+)";', src)
    assert match, name
    return match.group(1)


def test_page_versions_are_the_versions_the_backend_records_on_consent():
    assert _js_const("TERMS_VERSION") == rules.TERMS_VERSION
    assert _js_const("PRIVACY_VERSION") == rules.PRIVACY_VERSION
    # "approved" only when a legal approval is recorded (docs/LEGAL_PAGES.md, Legal review gate).
    assert _js_const("LEGAL_REVIEW_STATUS") == "not_recorded"


def test_public_routes_and_signup_links_point_at_the_pages():
    app = APP.read_text(encoding="utf-8")
    assert 'import LegalPage from "./pages/LegalPage";' in app
    assert '<Route path="/terms" element={<LegalPage doc="terms" />} />' in app
    assert '<Route path="/privacy" element={<LegalPage doc="privacy" />} />' in app
    signup = SIGNUP.read_text(encoding="utf-8")
    assert 'data-testid="signup-accept-terms"' in signup and 'data-testid="signup-accept-privacy"' in signup
    assert 'to="/terms"' in signup and 'to="/privacy"' in signup
    assert 'data-testid="signup-terms-link"' in signup and 'data-testid="signup-privacy-link"' in signup
    assert "TERMS_VERSION" in signup and "PRIVACY_VERSION" in signup
    # Opening the document must not lose the half-completed sign-up form.
    assert signup.count('target="_blank" rel="noopener noreferrer"') >= 2


def test_pages_show_the_version_and_no_draft_notice_and_cover_the_register_windows():
    page = PAGE.read_text(encoding="utf-8")
    for needle in ("Version {meta.version}", 'data-testid={`legal-${doc}-version`}', "TERMS_SECTIONS", "PRIVACY_SECTIONS"):
        assert needle in page, needle
    # People agree to this text, so nothing on either page may call it a draft or unfinished.
    for gone in ("legal review", "draft pending", "draft-notice", "legal_review_status"):
        assert gone not in page.lower(), gone
    # The privacy text states the decided retention windows (register §2) and
    # the minor communication posture, and never claims things that are not built.
    for needle in ("Download them before you delete your account; afterwards, email support@equine-sync.com",
                   "Download your records before you delete; afterwards, email support@equine-sync.com",
                   "restored by an admin for 30 days",
                   # 3e5-4 (founder, 15 Nov 2026): the page says what is true today; the 90-day removal is not
                   # switched on, and production keeps monthly and yearly backups.
                   "removing them 90 days after deletion is being built and is not yet switched on",
                   "A legal hold stops an account being deleted",
                   "kept for seven years", "routed to the guardian, or copied to the guardian",
                   "We do not sell personal data", "Stripe Connected Accounts"):
        assert needle in page, needle
    # Founder 31-2 (14 Nov 2026): no export after deletion; download first, then email support.
    for forbidden in ("payments are live", "signatures are live", "SMS is live", "certified",
                      "export your records for 30 days", "30-day export window",
                      "irreversible deletion completes within 90 days", "irreversible deletion within 90 days",
                      "Routine backups are kept for 30 days",
                      # CodeRabbit on #1529: a held deletion is refused, not queued (routes/account.py HELD_MESSAGE).
                      "the deletion then waits until the hold is lifted"):
        assert forbidden not in page, forbidden


def test_privacy_policy_answers_the_store_forms_and_keeps_the_carrier_language():
    """The App Store privacy labels and the Play Data safety form are filled
    from this page: every category, purpose, processor, the no-tracking
    statement, the in-app deletion path, and the minors posture must be on it.
    The SMS sentences carriers require moved here from the static page."""
    page = PAGE.read_text(encoding="utf-8")
    for needle in (
        # scope and identity
        "www.equine-sync.com", "support@equine-sync.com", "Apple App Store privacy labels", "Google Play Data safety",
        # categories, linked or not, and what is not collected
        "Linked to your account", "we do not ask for or collect human health data", "What we do not collect",
        "advertising identifier",
        # purposes and tracking
        "not used to train AI models", "does not ask for App Tracking Transparency permission",
        # processors and SDKs
        "MongoDB Atlas", "Cloudflare R2", "Stripe", "Resend", "Twilio", "DocuSign", "OpenAI", "Render", "Vercel", "Sentry",
        "Google Firebase Cloud Messaging", "RevenueCat",
        # store billing
        "hashed transaction reference", "We never see or store your card",
        # SMS carrier language, verbatim from the registered program page
        "Message frequency varies. Message and data rates may apply. Reply HELP for help. Reply STOP to opt out.",
        "Text messaging originator opt-in data and consent will not be shared with third parties.",
        "does not sell, rent, or share mobile opt-in information, phone numbers, or SMS consent data",
        # push and permissions
        "push token", "The apps ask for no other device permission",
        # minors
        "does not knowingly create an account for a child under 13", "guardian-only messaging under 13, guardian copy from 13 to 17",
        # retention and deletion
        "Backups of our database are kept for up to a year", "daily copies for 7 days, weekly copies for 4 weeks, monthly copies for 12 months and one yearly copy", "(the photo's stored image file is not yet deleted)", "When you ask to delete your account, unless a legal hold covers it, your name", "If a legal hold covers your account, it can't be deleted until the hold is lifted; ask again once it is lifted, or contact support@equine-sync.com with questions.", "Crash reports in Sentry are kept for 90 days",
        "10. Deleting your account", "Settings, Your Data, Delete Account", "acknowledge deletion requests within 5 business days",
        # rights, security, transfers
        "data portability", "encrypted in transit", "processed in the United States",
    ):
        assert needle in page, needle
    # The anchor the store listings use.
    assert "export const sectionId" in page and "id={sectionId(heading)}" in page
    # Terms carry the SMS program terms from the static page.
    for needle in ("EquineSync Urgent Alerts", "up to 4 messages per month", "Reply STOP to cancel",
                   "Consent to receive SMS messages is not required to purchase or use EquineSync",
                   "Wireless carriers are not liable for delayed or undelivered messages"):
        assert needle in page, needle


def test_the_privacy_policy_names_the_crm_and_what_it_holds():
    """Attio is named before anything is sent to it: what a demo request holds, why, who gets it, and how it ends."""
    page = PAGE.read_text(encoding="utf-8")
    privacy = page[page.index("const PRIVACY_SECTIONS"):page.index("export const sectionId")]

    def section(number):
        start = privacy.index(f'["{number}. ')
        return privacy[start:privacy.index(f'["{number + 1}. ')]
    for number, needle in (
            (2, "Demo requests: if you ask for a demo on our website, your name, email address, and role"),
            (3, "answering demo requests and keeping a customer record for each barn"),
            (4, "Attio (our customer records: demo requests, and for each customer barn its name, plan, price, billing status "
                "and dates, counts of horses and people, and contact email)"),
            (9, "we also remove your email address from that barn's record in Attio soon afterwards"),
            (9, "Demo requests stay in Attio until we no longer need them or you ask us to delete them")):
        assert needle in section(number), (number, needle)


def test_the_privacy_policy_says_a_facilitys_own_records_keep_a_persons_details():
    """Founder, 17 Dec 2026: a barn's own records keep a person's name and contact details after the account is deleted,
    and the policy says so. It used to say they were removed, which no deletion does. Section 10 names what does go."""
    page = PAGE.read_text(encoding="utf-8")
    privacy = page[page.index("const PRIVACY_SECTIONS"):page.index("export const sectionId")]
    keep = privacy[privacy.index('["9. '):privacy.index('["10. ')]
    deleting = privacy[privacy.index('["10. '):privacy.index('["11. ')]
    for needle in ("A facility's own records, such as its client and rider records, shifts, tasks, time clock entries, "
                   "training plans, signed forms and its change log, stay with the facility too.",
                   "What these records say about you, such as your name and contact details, stays on them, except for "
                   "what is listed as removed in Settings, Your Data, Delete Account."):
        assert needle in keep, needle
    assert ("Deleting your account removes your name, email address, phone number, password and photo from your account "
            "at once and ends your sign-in.") in deleting
    assert "identifying details" not in privacy


def test_the_privacy_policy_says_what_is_kept_on_a_persons_device():
    """Founder, 17 Dec 2026. It used to say the browser stored only the session token and preferences. Drafts, files,
    waiting records and device identifiers are kept there too; drafts and files can stay after they are received."""
    page = PAGE.read_text(encoding="utf-8")
    privacy = page[page.index("const PRIVACY_SECTIONS"):page.index("export const sectionId")]
    collected = privacy[privacy.index('["2. '):privacy.index('["3. ')]
    assert ("EquineSync uses no advertising or cross-site tracking cookies. Your browser or the app keeps a few "
            "things on your device: the session token that keeps you signed in, your preferences, and identifiers"
            " for that device used for notifications, sign-in and saved drafts. It also keeps records waiting for"
            " a connection, and drafts and files you attached, which can stay on your device after they reach us."
            " If sign-up has to reload, it keeps what you typed, but never your password, in that tab.") in collected
    assert "stores only the session token" not in page


def test_a_new_version_reminds_people_who_agreed_to_an_earlier_one_and_never_holds_them(monkeypatch):
    """Checked against every published pair, so each new version date is checked with the dates before it."""
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_prompt,terms_hold")
    assert terms_prompt.hold_enabled()
    when = {"terms_accepted_at": "2026-09-20T00:00:00Z", "privacy_accepted_at": "2026-09-20T00:00:00Z"}
    current = (rules.TERMS_VERSION, rules.PRIVACY_VERSION)
    seen = []
    for terms in rules.PUBLISHED_TERMS_VERSIONS:
        for privacy in rules.PUBLISHED_PRIVACY_VERSIONS:
            for kept_in in terms_prompt.RECORD_FIELDS:
                person = {"id": "person", "birthdate": "1990-01-01",
                          kept_in: {"terms_version": terms, "privacy_version": privacy, **when}}
                state = terms_prompt.status_for(person)["state"]
                assert state == ("current" if (terms, privacy) == current else "older"), (terms, privacy, kept_in)
                assert not terms_prompt.hold_blocks(person, "/api/horses"), (terms, privacy, kept_in)
                seen.append(state)
    assert {"older", "current"} <= set(seen)
    # The hold is on here: it holds a person with no agreement on record.
    assert terms_prompt.hold_blocks({"id": "nobody", "birthdate": "1990-01-01"}, "/api/horses")


def test_the_react_pages_are_the_only_copies():
    """The static SMS-era pages under frontend/public shadowed the versioned
    pages through vercel.json rewrites; both are gone so /privacy and /terms
    serve one document with one version stamp."""
    frontend = ROOT / "frontend"
    assert not (frontend / "public" / "privacy").exists()
    assert not (frontend / "public" / "terms").exists()
    vercel = json.loads((frontend / "vercel.json").read_text(encoding="utf-8"))
    sources = [r["source"] for r in vercel.get("rewrites", [])]
    assert "/privacy" not in sources and "/terms" not in sources and "/privacy/" not in sources
    assert sources == ["/(.*)"]


def test_doc_records_the_versioning_rule_and_the_legal_review_gate():
    doc = DOC.read_text(encoding="utf-8")
    for needle in ("TERMS_VERSION", "PRIVACY_VERSION", "legalVersions.js", "core/signup_requirements.py",
                   "not_recorded", "Legal review gate", "/terms", "/privacy"):
        assert needle in doc, needle


def test_terms_payments_section_states_the_cancellation_rule():
    """Founder 31-3 (14 Nov 2026; the 12 Nov refund rule): cancelling stops renewal, the plan runs to the end of the
    period, and the time left is not refunded. It belongs to the Terms' Payments section, not anywhere on the page."""
    page = PAGE.read_text(encoding="utf-8")
    terms = page[page.index("const TERMS_SECTIONS"):page.index("const PRIVACY_SECTIONS")]
    payments = terms[terms.index('["4. Payments"'):terms.index('["5. Acceptable use"')]
    for needle in ("Cancelling stops it renewing", "keeps working until the end of the period already paid for",
                   "the time left in that period is not refunded",
                   "Deleting your account cancels a card plan at once, and the time left is not refunded either",
                   "cancelled in that store, under its rules"):
        assert needle in payments, needle
