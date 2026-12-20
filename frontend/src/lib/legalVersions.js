// Versioned legal documents. The backend records these versions on every
// sign-up consent (core/signup_requirements.py TERMS_VERSION and
// PRIVACY_VERSION); a test pins the two files to the same values, so a new
// version of either document is one change here and two there: the constant,
// and the new date appended to its PUBLISHED_* list, keeping the earlier ones.
export const TERMS_VERSION = "2026-09-14";
export const PRIVACY_VERSION = "2026-12-17";

// Draft status: the text is engineering's draft pending legal review. Both
// pages say so on screen until the founder records legal approval and
// flips this to "approved" alongside a new version stamp.
export const LEGAL_REVIEW_STATUS = "draft_pending_legal_review";

export const LEGAL_DOCS = {
  terms: { path: "/terms", title: "Terms of Service", version: TERMS_VERSION },
  privacy: { path: "/privacy", title: "Privacy Policy", version: PRIVACY_VERSION },
};
