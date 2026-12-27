// Versioned legal documents. The backend records these versions on every
// sign-up consent (core/signup_requirements.py TERMS_VERSION and
// PRIVACY_VERSION); a test pins the two files to the same values, so a new
// version of either document is one change here and two there: the constant,
// and the new date appended to its PUBLISHED_* list, keeping the earlier ones.
export const TERMS_VERSION = "2026-12-27";
export const PRIVACY_VERSION = "2026-12-27";

// Whether legal approval is recorded (docs/LEGAL_PAGES.md). No page shows it:
// the draft notice came off both pages with version 2026-12-27.
export const LEGAL_REVIEW_STATUS = "draft_pending_legal_review";

export const LEGAL_DOCS = {
  terms: { path: "/terms", title: "Terms of Service", version: TERMS_VERSION },
  privacy: { path: "/privacy", title: "Privacy Policy", version: PRIVACY_VERSION },
};
