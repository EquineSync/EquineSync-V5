"""Terms of Service and Privacy Policy pages with versioned consent links.

The sign-up consent checkboxes (FD-06) link to public /terms and /privacy
pages; the version each page shows is the version core/signup_requirements.py
records on the account at sign-up, so the two are pinned to each other. The
text is a draft pending legal review and the pages say so.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import signup_requirements as rules  # noqa: E402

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
    assert _js_const("LEGAL_REVIEW_STATUS") == "draft_pending_legal_review"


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


def test_pages_show_the_version_and_the_draft_status_and_cover_the_register_windows():
    page = PAGE.read_text(encoding="utf-8")
    for needle in ("Draft pending legal review", "Version {meta.version}", 'data-testid={`legal-${doc}-version`}',
                   "TERMS_SECTIONS", "PRIVACY_SECTIONS", "LEGAL_REVIEW_STATUS"):
        assert needle in page, needle
    # The privacy text states the decided retention windows (register §2) and
    # the minor communication posture, and never claims things that are not built.
    for needle in ("export your records for 30 days", "restored by an admin for 30 days",
                   "irreversible deletion completes within 90 days unless a legal hold applies",
                   "kept for seven years", "routed to the guardian, or copied to the guardian",
                   "We do not sell personal data", "Stripe Connected Accounts"):
        assert needle in page, needle
    for forbidden in ("payments are live", "signatures are live", "SMS is live", "certified"):
        assert forbidden not in page, forbidden


def test_doc_records_the_versioning_rule_and_the_legal_review_gate():
    doc = DOC.read_text(encoding="utf-8")
    for needle in ("TERMS_VERSION", "PRIVACY_VERSION", "legalVersions.js", "core/signup_requirements.py",
                   "draft_pending_legal_review", "legal review", "/terms", "/privacy"):
        assert needle in doc, needle
