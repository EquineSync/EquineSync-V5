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


def test_the_privacy_policy_describes_the_ai_assistant_as_built():
    """Version 2026-12-28 (FD-2026-12-18-01): the in-app AI assistant, "where it is turned on". Each claim is tied to the
    code that makes it true, so a change there fails here until the page changes with it."""
    from core import retention
    from core.assistant import access, counters, permission, reports, tools

    page = PAGE.read_text(encoding="utf-8")
    privacy = page[page.index("const PRIVACY_SECTIONS"):page.index("export const sectionId")]

    def section(number):
        start = privacy.index(f'["{number}. ')
        return privacy[start:privacy.index(f'["{number + 1}. ')]
    for number, needle in (
            (2, "Questions to the in-app AI assistant, where it is turned on: what you type in its chat, sent to its AI "
                "provider with the earlier messages in the open chat, your barn's date and time zone, and the records it "
                "reads for the answer. A lesson can name its trainer and an adult rider. The conversation is not kept "
                "unless you use \\\"Report This Answer\\\" (see section 9)."),
            (2, "We keep a daily count of the questions each person and each barn ask, with what they cost and the kind of "
                "refusal when one is declined, and no text."),
            (3, "answers your questions from records your account can already open, read with the same access checks as "
                "the app's own screens: today, a horse's feed plan with the barn's meals, and the lessons on a given "
                "day."),
            (2, "We keep a record of your latest answer to the permission it asks for: which notice you allowed, when, and "
                "when you withdrew it; our audit log records each time you allow or withdraw it."),
            (3, "Our AI drafting features produce drafts only from sources you stage for that purpose; a person reviews every "
                "draft before it becomes a record"),
            (3, "It cannot change or delete your records, or send messages for you; all it keeps is the record of your "
                "permission, the daily count of questions and what you choose to report (section 9)."),
            (3, "Before your first question the chat names its AI provider, Anthropic, and asks for your permission, once for "
                "your account and again if its notice changes; no question is sent until you allow it. You can take it back in "
                "the chat with \\\"Withdraw Permission\\\": after that, none of your questions go to the provider "
                "until you allow it again."),
            (3, "Lessons with a young rider are left out, and names we recognize as a young rider's are replaced, before "
                "anything reaches the AI provider"),
            (4, "Anthropic (the in-app AI assistant's answers, where it is turned on; under zero data retention it does "
                "not keep what we send, unless the law requires it or to stop misuse, and no training on your data)"),
            (8, "The in-app AI assistant is not offered to any account the platform records as under 18 or to parent or "
                "guardian accounts, and lessons with a young rider are left out, and names we recognize as a young "
                "rider's are replaced, before anything reaches its AI provider"),
            (9, "consent and attestation records, your permission for the in-app AI assistant among them, signed forms) are "
                "kept for seven years"),
            (9, "The in-app AI assistant keeps no conversation: a conversation exists only in the open app, and is gone when "
                "you close the chat, close or reload the app, or sign out."),
            (9, "we keep that answer, the question it answers, up to ten messages before it and any note you add, so we can "
                "check the answer; only EquineSync platform staff can read them, and each reading is recorded"),
            (9, "Your own daily counts of questions (numbers, cost and the kind of any refusal, no text) are kept to apply "
                "usage limits and to track what the assistant costs"),
            (9, "a barn's counts stay with the barn. Your reports and your own counts are in your data export and are "
                "deleted when you delete your account.")):
        assert needle in section(number), (number, needle)

    # Who it is offered to is the access rule's list: a role added there is a role the page must name.
    assert access.ROLES == {"admin", "barn_owner", "barn_manager", "trainer",
                            "service_provider", "veterinarian", "farrier", "horse_owner"}
    assert ("It is offered to barn owners, managers, facility admins, trainers and service providers, and to horse "
            "owners whose recorded date of birth shows they are adults. It is not offered to riders, working students, "
            "grooms, parent or guardian accounts, or any account the platform records as under 18. An adult whose account "
            "has one of the roles it is offered to can use it even if they are also a child's guardian.") in section(3)
    # A guardian's own role is parent, which is refused; a horse owner may be linked as a child's guardian and still ask.
    guardians = (BACKEND / "routes" / "student_guardians.py").read_text(encoding="utf-8")
    assert 'GUARDIAN_USER_ROLES = {"parent", "horse_owner"}' in guardians
    assert "parent" not in access.ROLES and access.HORSE_OWNER == "horse_owner"
    # The permission: the notice names the provider section 4 names and says of the data what sections 3 and 4 say, the
    # route refuses a question without it before the question is counted or sent, and the record holds what section 2
    # says and no more.
    assert "Anthropic" in permission.NOTICE[0] and permission.given({}) is False
    assert "doesn't keep them unless the law requires it or to stop misuse" in permission.NOTICE[1]
    assert "names we recognize as a young rider's are replaced" in permission.NOTICE[1]
    # Section 2 says no less than the notice does of what is sent, and the lessons tool does carry those two names.
    assert "the earlier messages in the open chat, your barn's date and time zone, and the records it reads" in permission.NOTICE[0]
    assert "A lesson can name its trainer and an adult rider." in permission.NOTICE[0]
    # Every field a tool gives is listed here: a new one may be something sections 2 and 3 have to name.
    assert tools.HORSE_FEED.fields == ("horse_id", "feed_plan", "meals")
    assert set(tools.LESSONS_ON_DAY.fields) == {
        "id", "start_time", "start_at", "duration_min", "rider_name", "substitute_rider_name", "trainer_name",
        "horse_name", "location_name", "completed", "cancelled", "status", "outcome"}
    # A count row holds numbers, the cost and the kinds of refusal, and the day: a new field is a new thing to name.
    assert set(counters.EXPORT_FIELDS) == {
        "day", "created_at", "questions", "refusals", "provider_responses", "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_write_tokens", "cost_microdollars", "unknown_usage_requests",
        "unknown_usage_ceiling_microdollars"}
    assert set(permission.record("now")) == {"version", "allowed_at", "withdrawn_at"}
    route = (BACKEND / "routes" / "assistant_chat.py").read_text(encoding="utf-8")
    asks = route[route.index('@router.post("/chat")'):]
    assert asks.index("if not permission.given(user):") < asks.index("counters.reserve(") < asks.index("conversation.ask(")
    # Section 3 names what the tools read, and that they change no record: a new tool, or one that writes, changes it.
    assert [tool.name for tool in tools.TOOLS] == ["horse_feed", "lessons_on_day"], "name what a new tool reads"
    assert all(tool.method == "GET" for tool in tools.TOOLS)
    # "The lessons on a given day": the tool asks for a day every time, and the route keeps only that day's lessons, for
    # barn staff and for a family. Of the roles offered the assistant, only a horse owner has riders' lessons of their own.
    from core import barn_scope, own_lessons
    assert set(tools.LESSONS_ON_DAY.query_params) == {"day"}
    assert {role for role in access.ROLES if not barn_scope.is_barn_staff({"role": role})} == {
        "horse_owner", "service_provider", "veterinarian", "farrier"}
    assert own_lessons.ROLES & access.ROLES == {"horse_owner"}
    lessons = (BACKEND / "routes" / "operations.py").read_text(encoding="utf-8")
    lessons = lessons[lessons.index('@router.get("/lessons")'):]
    family, staff = lessons[:lessons.index("@router.", 1)].split("        q = _trainer_owned_filter(user)", 1)
    assert "if not barn_scope.is_barn_staff(user):" in family and "rows = await family_lesson_rows(db, user, riders)" in family
    assert ('return rows if local_day is None else [\n                row for row in rows if '
            '_on_local_day(row["start_time"], local_day, zone)]') in family
    assert "local_day, window = _asked_day(day)" in staff
    assert 'if _on_local_day(row.get("start_time"), local_day, zone):\n                        rows.append(row)' in staff
    # The export and the deletion of an account carry a person's reports and own counts, by user_id. Read as text:
    # importing core.account_lifecycle reaches for the database, and this file stays a static check.
    lifecycle = (BACKEND / "core" / "account_lifecycle.py").read_text(encoding="utf-8")
    for step, collection in (("ASSISTANT_REPORTS_STEP", reports.COLLECTION),
                             ("ASSISTANT_COUNTS_STEP", "assistant_daily_counts")):
        assert f'{step}: "{collection}",' in lifecycle and f'{step}: "user_id"' in lifecycle, step
        assert f"await db.{collection}.delete_many({{\"user_id\": uid}})" in lifecycle, collection
        assert f"await _step({step}, " in lifecycle, step
    # The export carries the person's own count rows (a barn's rows have no user_id) and the reports they sent.
    assert 'db[counters.COLLECTION].find({"kind": "person", "user_id": uid}' in lifecycle
    assert 'out["assistant_daily_counts"] = [counters.export_view(' in lifecycle
    assert 'db[reports.COLLECTION].find({"user_id": uid}' in lifecycle
    assert 'out["assistant_answer_reports"] = [reports.export_view(' in lifecycle
    # A report holds the question and at most the earlier turns a question may send; staff read it on a platform role,
    # and the reading is recorded before anything is shown.
    assert "MAX_EARLIER_TURNS = 10\n" in route and "REPORT_MAX_TURNS = MAX_EARLIER_TURNS + 1\n" in route
    staff_read = route[route.index('@router.get("/reports")'):]
    assert (staff_read.index("require_platform_role(user, *reports.STAFF_ROLES)")
            < staff_read.index("await audit.record_required(") < staff_read.index('return {"reports": shown'))
    # Reports are read by platform staff, and platform staff are never offered the assistant (section 3's list).
    assert access.may_ask({"role": "admin"}) and access.may_ask({"role": "barn_owner"})
    for staff in reports.STAFF_ROLES:
        assert not access.may_ask({"role": "admin", "platform_role": staff}), staff

    # The windows are the retention job's; that they are not yet applied is the blueprint's RETENTION_JOB_APPLY.
    assert reports.RETENTION_DAYS == retention.ASSISTANT_REPORT_RETENTION_DAYS == 30
    assert retention.ASSISTANT_COUNT_RETENTION_DAYS == 90
    window = ("Deleting a report 30 days after it is sent, and a daily count 90 days after its day, is built into our "
              "scheduled clean-up")
    assert window in section(9)
    blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
    apply = re.search(r"- key: RETENTION_JOB_APPLY\n\s+value: \"(\w+)\"", blueprint)
    assert apply, "render.yaml no longer sets RETENTION_JOB_APPLY"
    if apply.group(1) == "false":
        assert window + ", which is not yet switched on." in section(9)
    else:
        assert window + ", which is not yet switched on" not in section(9), "the clean-up is on: say the windows apply"

    # The processor is in the register the page points to.
    register = (ROOT / "docs" / "SERVICE_PROVIDER_REGISTER.md").read_text(encoding="utf-8")
    row = next(line for line in register.splitlines() if line.startswith("| Anthropic |"))
    for needle in ("the records its tools read", "young riders' lesson rows left out", "the barn's date and time zone",
                   "zero data retention on the account (Anthropic still keeps what the law requires or what it needs to "
                   "stop misuse), and no training", "sent only after the account has allowed it in the chat"):
        assert needle in row, needle


def test_the_store_answers_cover_the_ai_assistant():
    """The App Store and Play forms are filled from this doc; its assistant rows follow the page and the chat."""
    doc = DOC.read_text(encoding="utf-8")
    store = doc[doc.index("### The in-app AI assistant in the store forms"):doc.index("## Where the pieces are")]
    for needle in ("`AI_FEATURES` names `assistant_chat`", "`ANTHROPIC_API_KEY`",
                   "| Apple, data types | User Content → Other User Content: the questions typed in the chat",
                   "Usage Data → Product Interaction: a person's daily count of questions (numbers, cost and the kind of "
                   "any refusal, no text)",
                   "| Apple, linked to the user | Yes for both",
                   "| Apple, tracking | No. |",
                   "| Apple, purposes | App Functionality",
                   "| Play, data types | App activity → Other user-generated content",
                   "App activity → App interactions (the daily counts)",
                   "| Both, the records the tools read | No new type",
                   "| Play, collected or shared | Collected, not shared",
                   "| Play, processed ephemerally | No:",
                   "| Play, required or optional | Optional:",
                   "| Play, deletion | Covered by the account-deletion answer",
                   "| Both, children (Play Families) | Not offered to riders, working students, grooms, parent or "
                   "guardian accounts, or accounts recorded as under 18",
                   '| Play, AI-Generated Content policy (in-app reporting) | "Report This Answer" on every answer.',
                   "| Apple, guideline 5.1.2(i)", "| Apple, guideline 5.1.1(ii)"):
        assert needle in store, needle
    # Apple 5.1.2(i) and 5.1.1(ii): the rows say "Met" while the chat shows the server's notice, which names the
    # provider, with both answers, and offers the withdrawal. The screens are the assistant's components and every page
    # that imports them (the phone page among them), comments aside.
    screens = sorted((FRONTEND / "components" / "assistant").glob("*.js*"))
    screens += [page for page in sorted((FRONTEND / "pages").glob("*.jsx"))
                if "../components/assistant/" in page.read_text(encoding="utf-8")]
    code = "\n".join(line for path in screens if ".test." not in path.name
                     for line in path.read_text(encoding="utf-8").splitlines()
                     if not line.strip().startswith(("//", "*", "/*")))
    assert "permission.notice.map(" in code and "{ALLOW_LABEL}" in code and "{NOT_NOW_LABEL}" in code
    assert "{WITHDRAW_LABEL}" in code and 'api.delete(PERMISSION_PATH)' in code
    for label in ("Allow and Continue", "Not Now", "Withdraw Permission"):
        assert f'"{label}"' in code and f'"{label}"' in store, label
    assert store.count("| Met by the chat: ") == 2 and "Not met yet" not in store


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
