# Terms of Service and Privacy Policy pages

Status: `DRAFT_PENDING_LEGAL_REVIEW` — the public `/terms` and `/privacy` pages exist, the sign-up consent checkboxes (FD-2026-09-09-06) link to them, and the version each page shows is the version the backend records against the account at sign-up. The text is engineering's draft of how EquineSync is built to operate; it is not the binding version until legal review is recorded.

## Where the pieces are

| Piece | File |
| --- | --- |
| Pages | `frontend/src/pages/LegalPage.jsx` (one component, `doc="terms"` or `doc="privacy"`), routes `/terms` and `/privacy` in `frontend/src/App.js` |
| Versions shown on the pages and next to the consent checkboxes | `frontend/src/lib/legalVersions.js` (`TERMS_VERSION`, `PRIVACY_VERSION`, `LEGAL_REVIEW_STATUS`) |
| Versions recorded on the account at sign-up | `backend/core/signup_requirements.py` (`TERMS_VERSION`, `PRIVACY_VERSION`; `consent_record` writes them with the acceptance timestamps) |
| Consent links | `frontend/src/pages/Signup.jsx` consent step: each checkbox label links to its page in a new tab and names the version |
| Pin | `backend/tests/test_legal_pages.py` keeps the two version files equal and the pages, routes, links, and this document consistent |

## Versioning rule

A new version of either document is exactly two edits: the constant in `legalVersions.js` and the matching constant in `core/signup_requirements.py` (the test fails if they differ). The page shows the new stamp, sign-up records it, and existing accounts are asked to accept the new version at their next sign-in (that re-acceptance prompt is not built yet; until it is, the consent record on each account says which version was accepted).

## Legal review gate

`LEGAL_REVIEW_STATUS` is `draft_pending_legal_review`. Both pages show a draft notice and "Draft pending legal review" next to the version while it stays so. When the founder records legal approval:

1. Apply legal's text changes to `LegalPage.jsx`.
2. Set a new version in both constants.
3. Set `LEGAL_REVIEW_STATUS` to `approved` and update the test pin in the same change.
4. Record the approval and the version in `docs/FOUNDER_DECISIONS_2026-09-09.md`.

## What the draft text commits to

Only what is built and decided: role- and grant-scoped access; guardian-controlled minor accounts and guardian-routed or guardian-copied messages (FD-16); Stripe for payments and Connected Accounts for payouts; the retention windows of the service register (30-day export and recovery windows, 90-day irreversible deletion unless a legal hold applies, seven-year legal records); no sale of personal data; short-lived signed document links. It makes no claim about live signatures, SMS, certification, or anything behind a founder gate.
