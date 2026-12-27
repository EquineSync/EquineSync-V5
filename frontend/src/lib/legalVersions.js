// Versioned legal documents. The backend records these versions on every
// sign-up consent (core/signup_requirements.py TERMS_VERSION and
// PRIVACY_VERSION); a test pins the two files to the same values, so a new
// version of either document is one change here and two there: the constant,
// and the new date appended to its PUBLISHED_* list, keeping the earlier ones.
export const TERMS_VERSION = "2026-12-27";
export const PRIVACY_VERSION = "2026-12-28";

// Whether a legal approval of the two texts is recorded: "not_recorded" or
// "approved" (docs/LEGAL_PAGES.md, Legal review gate). No page shows it.
export const LEGAL_REVIEW_STATUS = "not_recorded";

export const LEGAL_DOCS = {
  terms: { path: "/terms", title: "Terms of Service", version: TERMS_VERSION },
  privacy: { path: "/privacy", title: "Privacy Policy", version: PRIVACY_VERSION },
};
