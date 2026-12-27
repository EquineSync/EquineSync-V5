# Terms of Service and Privacy Policy pages

Status: `DRAFT_PENDING_LEGAL_REVIEW` (recorded here and in `legalVersions.js`; no page shows it since version `2026-12-27`) — the public `/terms` and `/privacy` pages exist, the sign-up consent checkboxes (FD-2026-09-09-06) link to them, and the version each page shows is the version the backend records against the account at sign-up. The text says what is built and decided, and people agree to the version each page shows.

**Public URLs (canonical host from cutover, cutover plan section 4.6):** `https://www.equine-sync.com/privacy` and `https://www.equine-sync.com/terms`. These are the URLs the App Store Connect and Google Play listings cite, and `https://www.equine-sync.com/privacy#deleting-your-account` is the account-deletion resource Google Play asks for. Each page is the **only** copy: the static `frontend/public/privacy` and `frontend/public/terms` files from the SMS opt-in work, and the `vercel.json` rewrites that served them ahead of the React routes, were removed on 14 Sep 2026 (version `2026-09-14`); their carrier-required SMS language now lives in privacy section 6 and terms section 8, so the URLs registered for the SMS program keep answering with that language.

## What the privacy policy answers, and for whom

The privacy text is structured so each section answers a question the store forms ask. When the App Store privacy labels or the Play Data safety form are filled in, they are filled from this page, not the other way round.

| Store question | Privacy section |
| --- | --- |
| Data types collected, and whether linked to the user (Apple labels; Play "Data collected") | 2 (each category says "linked to your account"); what is not collected is listed explicitly |
| Purposes (Apple; Play "Data usage") | 3 |
| Data used to track the user across apps (Apple ATT) | 3: EquineSync does not track and asks for no ATT permission |
| Third parties and SDKs that receive data (Play "Data shared"; Apple third-party partners) | 4, 5, 7: every processor named, with its purpose; SDKs in the apps are Sentry, Firebase Cloud Messaging, and RevenueCat |
| Encryption in transit, secure handling (Play) | 12 |
| Retention and deletion (Play), in-app account deletion (Apple guideline 5.1.1(v), Play account-deletion policy) | 9 and 10, with the in-app path (Settings, Your Data, Delete Account), the email path, and the acknowledgement target |
| Children (Play Families and COPPA-style questions) | 8: guardian-created accounts, no accounts for under-13s without a guardian, guardian-only or guardian-copy messaging per FD-2026-09-09-16 and -19; a parent or guardian can ask in the app that a named adult, or the whole barn, stop contacting their child electronically, and EquineSync refuses those messages until the guardian withdraws the request (FD-2026-09-20-02); the same guardian rules apply to any email or text message the platform sends to a child (FD-2026-09-20-03) |
| Developer identity and contact (Play) | 1 and 15: `support@equine-sync.com`; the legal entity name and mailing address are not on the page yet |
| SMS program disclosures (carrier A2P registration) | 6, and terms section 8 for the program name, frequency, HELP/STOP, and carrier-liability sentences |

## Where the pieces are

| Piece | File |
| --- | --- |
| Pages | `frontend/src/pages/LegalPage.jsx` (one component, `doc="terms"` or `doc="privacy"`), routes `/terms` and `/privacy` in `frontend/src/App.js` |
| Versions shown on the pages and next to the consent checkboxes | `frontend/src/lib/legalVersions.js` (`TERMS_VERSION`, `PRIVACY_VERSION`, `LEGAL_REVIEW_STATUS`) |
| Versions recorded on the account at sign-up | `backend/core/signup_requirements.py` (`TERMS_VERSION`, `PRIVACY_VERSION`, and every published version in `PUBLISHED_TERMS_VERSIONS` and `PUBLISHED_PRIVACY_VERSIONS`; `consent_record` writes the versions the page showed with the acceptance timestamps, for public sign-up; as `registration`, for `POST /auth/register` (#1587 PR 2); and as `invitation`, for a new account made by accepting an invitation (#1587 PR 3). An existing account that agrees on an invitation's form to the current versions keeps it in `terms_acceptance`, as the agreement at sign-in does, with source `invitation`; a child's own login is neither asked nor recorded there) |
| Consent links | `frontend/src/pages/Signup.jsx` consent step, and `frontend/src/pages/AcceptInvite.jsx` when the invitation asks (#1587 PR 3): each checkbox label links to its page in a new tab and names the version |
| Pin | `backend/tests/test_legal_pages.py` keeps the two version files equal and the pages, routes, links, and this document consistent |

## Versioning rule

A new version of either document is exactly three edits: the constant in `legalVersions.js`, the matching constant in `core/signup_requirements.py` (the test fails if they differ), and the new date appended to that file's `PUBLISHED_TERMS_VERSIONS` or `PUBLISHED_PRIVACY_VERSIONS`, keeping every earlier date (#1587: a page or an installed app still showing an earlier version is then recorded as having shown it; `test_signup_shown_versions.py` fails if the current version isn't the last one listed or an earlier one is gone). Release the API before the web app: until the API knows the new date, a sign-up from the new page is recorded as unconfirmed, and with `IDENTITY_FEATURES=account_terms` on it is refused (the page then says our server doesn't have the newer version yet and to try again later, and keeps both boxes as they were). The same holds for accepting an invitation, checked the same way (#1587 PR 3). With the switch on, either order refuses some sign-ups until both are out: API first refuses pages still showing the old version (they are told to reload, which helps once the web app is out); web first refuses the new page (it is told to try again later, and keeps what was typed for a reload). The page shows the new stamp, sign-up records it, and existing accounts are asked to accept the new version at their next sign-in: with `IDENTITY_FEATURES=terms_prompt` on, an account that agreed to an earlier version sees a reminder in the app that does not block, and agrees at `/agree` (#1587 PR 5a); with `terms_hold` also on, an account with no agreement on record is held until it agrees, and can still sign in and out (with two-step sign-in), reset its password, record a missing date of birth, sign out everywhere, download its data and delete the account (PR 5b). With `terms_prompt` off, the consent record on each account says which version was accepted.

## Legal review gate

`LEGAL_REVIEW_STATUS` is `draft_pending_legal_review` until the founder records legal approval. The pages no longer show it: version `2026-12-27` of both documents took off the draft notice, the words next to the version, and the two sentences in the Privacy Policy (sections 1 and 15) that put the legal entity name and mailing address off until legal review. Nothing else in either text changed. When the founder records legal approval:

1. Apply legal's text changes to `LegalPage.jsx`.
2. Set a new version in both constants.
3. Set `LEGAL_REVIEW_STATUS` to `approved` and update the test pin in the same change.
4. Record the approval and the version in `docs/FOUNDER_DECISIONS_2026-09-09.md`.

## What the draft text commits to

Only what is built and decided: role- and grant-scoped access; guardian-controlled minor accounts and guardian-routed or guardian-copied messages (FD-16); Stripe for payments and Connected Accounts for payouts, and App Store / Google Play subscriptions through RevenueCat (FD-2026-09-11-03); the retention windows of the service register (the 30-day recovery window; no export after deletion: download first, then email support, founder 31-2, 14 Nov 2026; a 90-day deletion target subject to legal hold, seven-year legal records, database backups retained up to a year on the observed schedule, 90-day crash reports); self-service account deletion and export (`routes/account.py`); no sale of personal data, no advertising, no tracking; push tokens through Firebase Cloud Messaging; the named processors of the service provider register; short-lived signed document links; US processing. Version `2026-12-15` names Attio, the CRM: what a website demo request holds (from a visitor with no account, so not linked to one), why a customer record is kept for each barn, what it holds, and how a contact email and a demo request leave it. Deleting a demo request there is done by hand when a person asks; nothing does it on its own. Version `2026-12-17` says what a facility's own records keep after an account is deleted: a person's name and contact details stay on them (founder, 17 Dec 2026), except for what the deletion page lists as removed. Before it, section 9 said those details were removed, which the code never did. It also says, in section 2, what is kept on a person's device (founder, 17 Dec 2026): the session token, preferences, identifiers for that device, records waiting for a connection, drafts and attached files (which can stay there after they reach us), and what was typed at a sign-up that has to reload, never the password. Before it, that paragraph said the browser kept only the session token and preferences. That paragraph must change if analytics, session recording or another on-device identifier is ever turned on in production. SMS and DocuSign are described as "where enabled" because they sit behind founder gates. It makes no claim about live signatures, SMS, certification, or anything behind a founder gate.
