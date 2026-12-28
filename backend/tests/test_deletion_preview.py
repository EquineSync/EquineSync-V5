"""The preview /settings/your-data shows before a person deletes their account (FF-43-R002; lead, 12 Nov 2026) says
what is removed, what ends, what is kept and what is held. Each line is pinned here to the code it describes
(core.account_lifecycle.anonymize_and_deactivate_user, finish_removals_of_deleted_accounts and core/retention.py), so
the words cannot drift from what deletion does. The real app over a real MongoDB: a seeded account is deleted through
POST /api/account/delete; the retry sweep and the legal hold run against a fresh database each.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from _signup_fixtures import signup_fields
from test_care_editor_recovery import run_db
from core import account_lifecycle as al
from core import background_jobs, barn_grants, corrections, retention, terms_prompt, trainer_billing_authority
from core.account_lifecycle import DELETION_PREVIEW
from core.signup_requirements import PRIVACY_VERSION, TERMS_VERSION


def _section(kind):
    return next(s for s in DELETION_PREVIEW if s["kind"] == kind)


def _line(kind, start):
    """The one line of a section that starts with ``start``: tests find lines by their words, not their position."""
    lines = [item for item in _section(kind)["items"] if item.startswith(start)]
    assert len(lines) == 1, (kind, start, _section(kind)["items"])
    return lines[0]


def test_the_preview_has_its_four_parts_in_order_and_the_page_can_read_it(client, isolated_app_database):
    assert [s["kind"] for s in DELETION_PREVIEW] == ["removed", "ended", "kept", "held"]
    r = client.post("/api/auth/signup", json={"email": f"pv_{uuid.uuid4().hex[:8]}@example.com", "password": "securepass1",
                                              "full_name": "Pat Preview", "role": "horse_owner",
                                              "tier": "individual_owner", **signup_fields("horse_owner")})
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    # The route serves the constant with the lines of the deletion steps whose features are on (FF-43-R005 (e)).
    assert client.get("/api/account/deletion-preview", headers=headers).json() == {"sections": al.deletion_preview()}


# The records the line about a barn's own records names, with the field that routes/backlog.py puts the name in.
BARN_RECORDS = {
    "staff_shifts": {"staff_name": "Pat Preview"},
    "staff_task_assignments": {"assigned_to": "Pat Preview", "completed_by_name": "Pat Preview"},
    "time_clock_entries": {"staff_name": "Pat Preview"},
    "training_plans": {"trainer_name": "Pat Preview"},
    "digital_forms": {"signed_by_name": "Pat Preview"},
}


def _correction_rows(uid):
    """FF-43-R004 PR 2 (core/corrections.py): a dose Pat corrected, a message Pat corrected, and Pat's date of birth as
    support corrected it. Nothing writes the store yet (PR 3 does); these say what deletion does with its rows."""
    common = {"at": "2026-12-19T00:00:00Z", "correlation_id": None, "retry_key": None, "audit_action_id": None}
    as_pat = {"user_id": uid, "role": "horse_owner", "platform_role": None}
    return [
        {"id": "cr_dose", "kind": "dose", "target": {"resource_type": "medication_administration_log", "id": "dose_1",
                                                     "barn_id": "barn_other"},
         "fields": ["dose_amount"], "before": {"dose_amount": "5 ml"}, "after": {"dose_amount": "2.5 ml"},
         "reason": {"text": "Wrong syringe"}, "operator": as_pat,
         "authority": {"kind": "barn_role", "ref": "horse_owner"}, **common},
        {"id": "cr_message", "kind": "message", "target": {"resource_type": "message", "id": "msg_1", "barn_id": None},
         "fields": ["body"], "before": {"version": 1}, "after": {"version": 2}, "reason": None, "operator": as_pat,
         "authority": {"kind": "self", "ref": uid}, **common},
        {"id": "cr_birthdate", "kind": "birthdate", "target": {"resource_type": "user", "id": uid, "barn_id": None},
         "fields": ["birthdate"], "before": None, "after": None, "reason": {"text": "Passport checked"},
         "operator": {"user_id": "support_1", "role": "admin", "platform_role": "support"},
         "authority": {"kind": "platform_role", "ref": "support"}, **common},
    ]


@pytest.fixture
def deleted(client, isolated_app_database, monkeypatch):
    """A person with a little of everything, deleted through the real route."""
    db = isolated_app_database
    calls = {}

    async def purge(db_, user_id, *, at):
        calls["rider_health"] = user_id
        return {}

    async def revoke(db_, user_id):
        calls["gmail"] = user_id

    monkeypatch.setattr("core.rider_health.purge_for_account", purge)
    monkeypatch.setattr("core.inbox_gmail.revoke_for_user", revoke)
    r = client.post("/api/auth/signup", json={"email": f"pv_{uuid.uuid4().hex[:8]}@example.com", "password": "securepass1",
                                              "full_name": "Pat Preview", "role": "horse_owner",
                                              "tier": "individual_owner", "phone": "555-0100",
                                              **{k: v for k, v in signup_fields("horse_owner").items() if k != "phone"}})
    body = r.json()
    user, headers = body["user"], {"Authorization": f"Bearer {body['token']}"}
    uid, barn, email = user["id"], user["barn_id"], user["email"]
    db.users.update_one({"id": uid}, {"$set": {"photo_url": "https://example.invalid/me.jpg", "birthdate": "2000-02-03",
                                               "location": "Synthetic Town", "profile.display_name": "Coach Pat"}})
    db.owner_tack_items.insert_one({"id": "tack_1", "owner_user_id": uid})
    db.recurring_orders.insert_one({"id": "ro_1", "owner_user_id": uid})
    db.report_settings.insert_one({"id": "rset_1", "owner_user_id": uid, "barn_id": barn, "name": "Mine",
                                   "definition": {"family": "horse"}})
    db.guardian_links.insert_one({"id": "gl_1", "guardian_user_id": uid, "status": "active", "barn_id": barn})
    # Pat is the rider here: a guardian kept on past Pat's adulthood (FF-04-R013). Not Pat's link to end.
    db.guardian_links.insert_one({"id": "gl_2", "guardian_user_id": "guardian_other", "student_user_id": uid,
                                  "status": "continuing", "barn_id": barn})
    db.account_memberships.insert_one({"id": "am_1", "user_id": uid, "membership_status": "active"})
    grants = db[barn_grants.COLLECTION]
    grants.insert_one({"id": "bg_cover", "grantor_user_id": uid, "grantee_user_id": "staff_a", "barn_id": barn,
                       "kind": barn_grants.LESSON_COVER, "status": "active"})
    grants.insert_one({"id": "bg_invoice", "grantor_user_id": uid, "grantee_user_id": "staff_b", "barn_id": barn,
                       "kind": barn_grants.INVOICE_AUTHORITY, "status": "active"})
    grants.insert_one({"id": "bg_received", "grantor_user_id": "manager_c", "grantee_user_id": uid, "barn_id": barn,
                       "kind": barn_grants.INVOICE_AUTHORITY, "status": "active"})
    db[trainer_billing_authority.GRANTS].insert_one({"id": "tb_given", "grantor_user_id": uid, "grantee_user_id": "asst_d",
                                                     "actions": ["draft_invoice"], "status": "active"})
    db[trainer_billing_authority.GRANTS].insert_one({"id": "tb_received", "grantor_user_id": "trainer_e",
                                                     "grantee_user_id": uid, "actions": ["read_issuer"],
                                                     "status": "active"})
    db.horses.insert_one({"id": "h_1", "barn_id": barn, "owner_id": uid, "name": "Bramble"})
    db.owners.insert_one({"id": "own_1", "user_id": uid, "barn_id": "barn_other", "full_name": "Pat Preview",
                          "email": email, "phone": "555-0100"})
    db.riders.insert_one({"id": "rid_1", "user_id": uid, "barn_id": "barn_other", "full_name": "Pat Preview",
                          "birthdate": "2000-02-03"})
    db.invoices.insert_one({"id": "inv_1", "barn_id": barn, "owner_id": uid, "total": 50})
    db.payments.insert_one({"id": "pay_1", "barn_id": barn, "amount_cents": 5000})
    db.subscriptions.insert_one({"id": "sub_1", "owner_user_id": uid, "barn_id": barn, "billing_provider": "manual",
                                 "status": "canceled"})
    db.messages.insert_one({"id": "msg_1", "from_user_id": uid, "from_name": "Pat Preview", "body": "Hello"})
    db.incidents.insert_one({"id": "inc_1", "barn_id": barn, "reported_by_user_id": uid, "reported_by": "Pat Preview"})
    db.audit_log.insert_one({"id": "a_1", "actor_user_id": uid, "actor_email": email, "action": "horse.updated",
                             "barn_id": barn})
    db[corrections.COLLECTION].insert_many(_correction_rows(uid))
    for name, data in BARN_RECORDS.items():
        record = {"id": f"rec_{name}", "barn_id": "barn_other", "data": dict(data)}
        db[name].insert_one(dict(record))
        db.backlog_audit_events.insert_one({"id": f"log_{name}", "barn_id": "barn_other", "collection": name,
                                            "actor_id": uid, "actor_name": "Pat Preview", "before": None,
                                            "after": record})
    # Founder 21m (core/provider_brought_in): how owners and barns brought this person in as a provider, and a record
    # naming them as the one who brought another provider in.
    db.users.update_one({"id": uid}, {"$set": {"provider_brought_in": [{"via": "ledger_share", "grant_id": "g_1",
                                                                        "by_user_id": "owner_f", "at": "2026-11-01"}],
                                               "invited_via_grant_id": "g_0", "invited_by_id": "owner_f"}})
    # Another provider's own list names this person as the one who brought them in: it stays with them.
    db.users.insert_one({"id": "provider_g", "role": "veterinarian", "account_status": "active",
                         "provider_brought_in": [{"via": "ledger_share", "grant_id": "g_2", "by_user_id": uid}]})
    db.provider_brought_in_records.insert_many([
        {"_id": f"{uid}:g_1", "provider_user_id": uid, "grant_id": "g_1", "by_user_id": "owner_f", "via": "ledger_share"},
        {"_id": "provider_g:g_2", "provider_user_id": "provider_g", "grant_id": "g_2", "by_user_id": uid,
         "via": "ledger_share"}])
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    return db, uid, email, calls


def test_removed_is_what_deletion_removes(client, deleted):
    db, uid, email, calls = deleted
    row = db.users.find_one({"id": uid}, {"_id": 0})
    # "Your name, email address, phone number and photo on your account, and your password: you can no longer sign in."
    assert "name, email address, phone number and photo on your account, and your password" in \
        _line("removed", "Your name, email address, phone number")
    assert row["full_name"] == "Deleted User" and row["email"] != email and row["email"].startswith("deleted-")
    assert row["phone"] is None and row["photo_url"] is None and row["password_hash"].startswith("!")
    assert client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).status_code in (401, 403)
    # "Your rider health records, your tack list, your recurring orders and the report settings you saved."
    _line("removed", "Your rider health records, your tack list, your recurring orders and the report settings you "
                     "saved")
    assert calls["rider_health"] == uid
    assert db.owner_tack_items.count_documents({"owner_user_id": uid}) == 0
    assert db.recurring_orders.count_documents({"owner_user_id": uid}) == 0
    assert db.report_settings.count_documents({"owner_user_id": uid}) == 0
    # "Your Gmail connection, if you connected one."
    _line("removed", "Your Gmail connection")
    assert calls["gmail"] == uid
    # "If you are a provider, the record of how owners and barns brought you in."
    _line("removed", "If you are a provider, the record of how owners and barns brought you in")
    assert db.provider_brought_in_records.count_documents({"provider_user_id": uid}) == 0
    assert "provider_brought_in" not in row and "invited_via_grant_id" not in row
    assert "invited_by_id" not in row                     # set by the share's mark, so it goes with it
    # Where this person brought another provider in, that provider's record stays, as history of the share.
    assert db.provider_brought_in_records.count_documents({"provider_user_id": "provider_g", "by_user_id": uid}) == 1
    assert db.users.find_one({"id": "provider_g"})["provider_brought_in"][0]["by_user_id"] == uid
    assert not row.get("deletion_cleanup_incomplete"), "every step finished, so nothing is left to retry"


def test_ended_is_what_deletion_ends_and_what_it_leaves(deleted):
    db, uid, _, _ = deleted
    # "Guardian links where you are the guardian, and your barn memberships."
    _line("ended", "Guardian links where you are the guardian, and your barn memberships")
    assert db.guardian_links.find_one({"id": "gl_1"})["status"] == "revoked"   # ended, and the row kept as history
    assert db.guardian_links.find_one({"id": "gl_2"})["status"] == "continuing", "Pat's own guardian is not Pat's"
    assert db.account_memberships.find_one({"id": "am_1"})["membership_status"] == "ended"
    # "Staff access you were given, and lesson cover you gave. Invoice authority and invoice drafting you gave stay
    # with the person you gave them to."
    _line("ended", "Staff access you were given, and lesson cover you gave. Invoice authority and invoice-draft "
                   "preparation you gave at a barn stay with the person you gave them to.")
    grants = db[barn_grants.COLLECTION]
    assert grants.find_one({"id": "bg_received"})["status"] not in barn_grants._OPEN
    assert grants.find_one({"id": "bg_cover"})["status"] not in barn_grants._OPEN
    assert grants.find_one({"id": "bg_invoice"})["status"] == "active"
    # "... trainer-program billing permissions, whether you gave them or were given them."
    assert "trainer-program billing permissions, whether you gave them or were given them" in \
        _line("ended", "Horse sharing and leases")
    for grant in ("tb_given", "tb_received"):
        assert db[trainer_billing_authority.GRANTS].find_one({"id": grant})["status"] == "revoked", grant


def test_kept_is_what_deletion_leaves(deleted):
    db, uid, email, _ = deleted
    assert "a horse's history stays with the horse, including horses you owned" in _line("kept", "Horse records")
    assert db.horses.find_one({"id": "h_1"})["owner_id"] == uid
    # "Your account record without the details removed above: your date of birth, location and sign-up profile stay."
    assert "date of birth, location and sign-up profile stay on it" in _line("kept", "Your account record")
    row = db.users.find_one({"id": uid})
    assert row["birthdate"] == "2000-02-03" and row["location"] == "Synthetic Town"
    assert row["profile"]["display_name"] == "Coach Pat"
    # The sign-up form's record of the two agreements, as core/signup_requirements.consent_record writes it. Someone who
    # joined by an invitation has none.
    # #1587 PR 4 (the lead's words, #2102): the same line covers an agreement a guardian gave for a child, which deletion
    # keeps too (core/guardian_terms.py). It shows whatever the switch: it starts with "if", and records outlive it.
    # #1588 (the lead's words, #2088): a deleted account keeps its agreements to the emergency vet Authorization
    # Record's disclaimer too, internet address included, as it keeps these, and the same line says so.
    assert _line("kept", "If you agreed to the Terms of Service") == (
        "If you agreed to the Terms of Service and the Privacy Policy, for yourself or for a child, or a parent or "
        "guardian agreed for you, or you agreed to the emergency vet Authorization Record's disclaimer, the record of "
        "it: which versions, the dates, and the internet address it was agreed from. It is the evidence of the "
        "agreement: kept for at least seven years.")
    agreed = row["signup_consent"]
    assert (agreed["terms_version"], agreed["privacy_version"]) == (TERMS_VERSION, PRIVACY_VERSION)
    assert agreed["terms_accepted_at"] and agreed["privacy_accepted_at"] and agreed["ip"]
    # "A barn's client and rider records about you, which belong to the barn."
    _line("kept", "A barn's client and rider records about you")
    assert db.owners.find_one({"id": "own_1"})["email"] == email
    assert db.riders.find_one({"id": "rid_1"})["full_name"] == "Pat Preview"
    _line("kept", "Bills, payments and your plan's history")
    assert db.invoices.find_one({"id": "inv_1"}) and db.payments.find_one({"id": "pay_1"})
    assert db.subscriptions.find_one({"id": "sub_1"})
    # "...where they name you, your name stays as it was written."
    _line("kept", "Messages you sent and reports you filed")
    assert db.messages.find_one({"id": "msg_1"})["from_name"] == "Pat Preview"
    assert db.incidents.find_one({"id": "inc_1"})["reported_by"] == "Pat Preview"
    # The audit trail, as core/audit.py fills a line from the request that made it.
    assert _line("kept", "The record of who did what and when") == (
        "The record of who did what and when (the audit trail), which shows your email address as it was and the "
        "internet address and browser you used; billing set-up records; and your rider health consent choices: kept "
        "for at least seven years.")
    assert db.audit_log.find_one({"id": "a_1"})["actor_email"] == email
    # FF-43-R004 PR 2 (the lead, #1672): deletion keeps a correction record as it keeps that kind's own history, and
    # the kept line that says so for the kind says so for its record. A dose's is a horse's history, a message's goes
    # with the message, and one about the person's own date of birth with the audit trail, where that kind's audit rows
    # are. Pat's id stays where Pat made a correction, as on the audit rows.
    kept_by = {"dose": "Horse records, including care you logged", "message": "Messages you sent and reports you filed",
               "birthdate": "The record of who did what and when"}
    for row in _correction_rows(uid):
        _line("kept", kept_by[row["kind"]])
        assert db[corrections.COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) == row, row["id"]
    own = db.audit_log.find_one({"actor_user_id": uid, "action": "account.deletion_completed"})
    assert own["actor_email"] == email and own["ip"] and own["user_agent"]
    # The barn's own records, and the log routes/backlog.py keeps of changes to them.
    assert _line("kept", "Your name on a barn's own records") == (
        "Your name on a barn's own records, such as shifts, tasks, time clock entries, training plans and forms you "
        "signed, and in that barn's change log: beside the changes you made there, and in its copies of those "
        "records. These belong to the barn.")
    for name, data in BARN_RECORDS.items():
        assert db[name].find_one({"id": f"rec_{name}"})["data"] == data, name
        line = db.backlog_audit_events.find_one({"id": f"log_{name}"})
        assert (line["actor_name"], line["after"]["data"]) == ("Pat Preview", data), name


def test_the_periods_said_are_the_periods_the_code_keeps():
    audit = _line("kept", "The record of who did what and when")
    # "...billing set-up records; and your rider health consent choices: kept for at least seven years": each is a
    # legal record, and no pass removes one sooner.
    assert audit.endswith("kept for at least seven years.")
    for collection in ("audit_log", "billing_actions", "payment_profiles", "recurring_billing_rules",
                       "rider_health_consent_events"):
        assert collection in retention.LEGAL_RECORD_COLLECTIONS, collection
    assert retention.LEGAL_RECORD_RETENTION_DAYS >= 7 * 365
    # Lines with no period: no retention pass removes these records at all, so none is promised.
    removable = set(retention.SOFT_DELETE_COLLECTIONS) | set(retention.DELETED_ACCOUNT_COLLECTIONS) | \
        set(retention.LEGAL_RECORD_COLLECTIONS)
    for collection in ("horses", "users", "owners", "riders", "student_profiles", "invoices", "payments",
                       "subscriptions", "messages", "incidents", "backlog_audit_events"):
        assert collection not in removable, collection
    # A barn's own records have no one period to name: some are legal records, and the rest go once the barn has
    # archived them.
    assert set(BARN_RECORDS) <= removable
    # A deleted provider's licence checks are a legal record too (board #1708): kept seven years from the deletion,
    # which core/provider_credentials stamps as retention_from.
    checks = _line("kept", "If you are a provider, the record of each licence check")
    assert checks.endswith("kept for at least seven years.")
    assert retention.LEGAL_RECORD_COLLECTIONS["provider_credentials"] == "retention_from"
    # So is each review of a payee's payout account (lead, 15 Dec 2026), from the day it was recorded.
    reviews = _line("kept", "If you take payments, each review EquineSync records of your payout account")
    assert reviews == ("If you take payments, each review EquineSync records of your payout account (its outcome, its "
                       "date and the reviewer's note): kept for at least seven years.")
    assert retention.LEGAL_RECORD_COLLECTIONS["provider_kyc_reviews"] == "created_at"
    # The agreement to the Terms is on the users row, which no pass removes; the clean-up test below reads the field.
    agreed = _line("kept", "If you agreed to the Terms of Service")
    assert agreed.endswith("kept for at least seven years.")
    # So is the permission for the AI assistant, on the same row (test_assistant_permission.py runs the clean-up on it).
    allowed = _line("kept", "If you allowed the AI assistant")
    assert allowed.endswith("Kept for at least seven years.")
    for section in DELETION_PREVIEW:
        for line in section["items"]:
            if line not in (audit, checks, reviews, agreed, allowed):
                assert not any(word in line for word in ("days", "year", "month")), line
    # The legal page's unbuilt promises never appear here (lead, 12 Nov 2026).
    text = " ".join(item for s in DELETION_PREVIEW for item in s["items"])
    for untrue in ("30 days", "90 days", "backup", "export your records for"):
        assert untrue not in text, untrue


async def _deleted_person(db, uid):
    await db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Person",
                               "role": "horse_owner", "barn_id": f"barn-{uid}", "account_status": "active"})
    await db.owner_tack_items.insert_one({"id": f"tack-{uid}", "owner_user_id": uid})
    await db.recurring_orders.insert_one({"id": f"ro-{uid}", "owner_user_id": uid})
    return await db.users.find_one({"id": uid}, {"_id": 0})


class _FailingCollection:
    def __init__(self, real):
        self._real = real

    async def delete_many(self, *args, **kwargs):
        raise RuntimeError("synthetic database failure")

    def __getattr__(self, name):
        return getattr(self._real, name)


class _FailingLists:
    """The real database, except that removing a tack list or recurring orders fails."""

    def __init__(self, real):
        self._real = real

    def __getitem__(self, name):
        return self._real[name]

    def __getattr__(self, name):
        real = getattr(self._real, name)
        return _FailingCollection(real) if name in ("owner_tack_items", "recurring_orders") else real


def test_a_failed_step_is_tried_again_until_it_is_done(monkeypatch):
    """"Once your account is deleted, any of these steps that failed is tried again automatically, and support finishes
    it if it keeps failing." The barn contact step stops the deletion instead (test_account_deletion_barn_contact)."""
    assert _line("removed", "Once your account is deleted") == (
        "Once your account is deleted, any of these steps that failed is tried again automatically, and support "
        "finishes it if it keeps failing.")
    job = next(j for j in background_jobs.JOBS if j.name == "deletion_removal_retry")
    assert job.on_when_unset and job.switch == "DISABLE_DELETION_REMOVAL_RETRY" and job.cadence.startswith("hourly")

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)

    async def check(db):
        user = await _deleted_person(db, "dp-fail")
        await al.anonymize_and_deactivate_user(_FailingLists(db), user, performed_by=user)
        stamped = await db.users.find_one({"id": "dp-fail"})
        assert stamped["account_status"] == "deleted"
        assert {al.OWNER_TACK_STEP, al.RECURRING_ORDERS_STEP} <= set(stamped["deletion_cleanup_incomplete"])
        assert await db.owner_tack_items.count_documents({"owner_user_id": "dp-fail"}) == 1
        # A row written after the deletion by a request that raced it, with no step recorded, goes too.
        await _deleted_person(db, "dp-live")
        await db.users.insert_one({"id": "dp-raced", "account_status": "deleted"})
        await db.owner_tack_items.insert_one({"id": "tack-raced", "owner_user_id": "dp-raced"})

        dry = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert dry["accounts"] == 2 and dry["removed"] == 0
        assert await db.owner_tack_items.count_documents({}) == 3, "a dry run removes nothing"

        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["accounts"] == 2 and done["removed"] == 3 and done["failed"] == 0
        for uid in ("dp-fail", "dp-raced"):
            assert await db.owner_tack_items.count_documents({"owner_user_id": uid}) == 0, uid
            assert await db.recurring_orders.count_documents({"owner_user_id": uid}) == 0, uid
        left = (await db.users.find_one({"id": "dp-fail"})).get("deletion_cleanup_incomplete") or []
        assert al.OWNER_TACK_STEP not in left and al.RECURRING_ORDERS_STEP not in left
        # A live account's lists are its own.
        assert await db.owner_tack_items.count_documents({"owner_user_id": "dp-live"}) == 1
        assert await db.recurring_orders.count_documents({"owner_user_id": "dp-live"}) == 1
        assert (await al.finish_removals_of_deleted_accounts(db))["accounts"] == 0, "nothing left to finish"
    run_db(check)


def test_the_sweep_finishes_a_providers_brought_in_records_by_their_own_field(monkeypatch):
    """Founder 21m: the record of how a provider was brought in names them as provider_user_id, not owner_user_id; a
    deleted account's rows left behind (a failed step, or a racing write) go on the next pass, and a live provider's
    rows stay."""
    async def check(db):
        await db.users.insert_one({"id": "dp-pbi", "account_status": "deleted"})
        await db.users.insert_one({"id": "dp-pbi-live", "account_status": "active"})
        await db.provider_brought_in_records.insert_many([
            {"_id": "dp-pbi:g1", "provider_user_id": "dp-pbi", "grant_id": "g1"},
            {"_id": "dp-pbi-live:g2", "provider_user_id": "dp-pbi-live", "grant_id": "g2"}])
        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["removed"] == 1 and done["failed"] == 0
        assert await db.provider_brought_in_records.count_documents({"provider_user_id": "dp-pbi"}) == 0
        assert await db.provider_brought_in_records.count_documents({"provider_user_id": "dp-pbi-live"}) == 1
    run_db(check)


def test_the_sweep_also_finishes_a_gmail_revoke(monkeypatch):
    seen = []

    async def gmail(db, *, apply=True):
        seen.append(apply)
        return {"open_connections": 1, "revoked": int(apply), "failed": 0}
    monkeypatch.setattr(al, "revoke_gmail_of_deleted_accounts", gmail)

    async def check(db):
        assert (await al.finish_removals_of_deleted_accounts(db, apply=False))["gmail_revoked"] == 0
        assert (await al.finish_removals_of_deleted_accounts(db))["gmail_revoked"] == 1
    run_db(check)
    assert seen == [False, True]


def test_a_legal_hold_stops_the_deletion_and_the_later_clean_up(monkeypatch):
    """"A legal hold, which EquineSync places when records must be kept for a legal reason, stops an account being
    deleted until it is lifted. It also stops the later clean-up of the records it covers." (21f, founder 14 Nov 2026; tests/test_legal_hold_blocks_deletion.py has the routes.)"""
    assert _section("held")["items"] == [
        "A legal hold, which EquineSync places when records must be kept for a legal reason, stops an account being "
        "deleted until it is lifted. It also stops the later clean-up of the records it covers."]

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    old = (datetime.now(timezone.utc) - timedelta(days=retention.LEGAL_RECORD_RETENTION_DAYS + 30)).isoformat()
    support = {"id": "support-1", "role": "super_admin", "full_name": "Support"}

    async def check(db):
        user = await _deleted_person(db, "dp-held")
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic hold",
                                                scope={"user_id": "dp-held"}, placed_by=support)
        await db.audit_log.insert_many([{"id": "a-held", "actor_user_id": "dp-held", "action": "x", "ts": old},
                                        {"id": "a-free", "actor_user_id": "someone-else", "action": "x", "ts": old}])
        # The deletion reads the hold: nothing is written.
        with pytest.raises(al.AccountDeletionHeld):
            await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        assert (await db.users.find_one({"id": "dp-held"}))["account_status"] == "active"
        assert await db.owner_tack_items.count_documents({"owner_user_id": "dp-held"}) == 1
        assert await db.recurring_orders.count_documents({"owner_user_id": "dp-held"}) == 1
        # The later clean-up does too: past seven years the unheld audit row goes and the held one stays.
        await retention.run_retention_job(db, apply=True, trigger="admin", actor=support)
        assert await db.audit_log.find_one({"id": "a-held"}) is not None
        assert await db.audit_log.find_one({"id": "a-free"}) is None
        # Lifted, the deletion goes through.
        await retention.lift_legal_hold(db, hold["id"], lifted_by=support)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        assert await db.owner_tack_items.count_documents({"owner_user_id": "dp-held"}) == 0
    run_db(check)



def test_the_later_clean_up_of_a_deleted_account_keeps_the_agreement(monkeypatch):
    """The 90-day clean-up stamps the account row and leaves both records of an agreement, kept for seven years: the
    one given when the account was made and the one given later."""
    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    past = (datetime.now(timezone.utc) - timedelta(days=retention.DELETED_ACCOUNT_PURGE_DAYS + 1)).isoformat()
    agreed = {"terms_version": TERMS_VERSION, "privacy_version": PRIVACY_VERSION, "terms_accepted_at": past,
              "privacy_accepted_at": past, "ip": "203.0.113.9"}
    later = terms_prompt.acceptance_record(now_iso=past, ip="203.0.113.10", prior_state="older")
    records = {"signup_consent": agreed, "terms_acceptance": later}
    assert set(records) == set(terms_prompt.RECORD_FIELDS)   # every place an agreement is kept

    async def check(db):
        user = await _deleted_person(db, "dp-agreed")
        await db.users.update_one({"id": "dp-agreed"}, {"$set": records})
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        await db.users.update_one({"id": "dp-agreed"}, {"$set": {"deleted_at": past}})
        await retention.run_retention_job(db, apply=True, trigger="admin",
                                          actor={"id": "support-1", "role": "super_admin", "full_name": "Support"})
        row = await db.users.find_one({"id": "dp-agreed"})
        assert row["retention_purged_at"] and {name: row.get(name) for name in records} == records
    run_db(check)


def test_the_later_clean_up_of_a_deleted_account_keeps_the_vet_disclaimer_agreements(monkeypatch):
    """#1588: the latest agreement of each kind to the emergency vet Authorization Record's disclaimer, internet
    address included, is on the account row; deletion and the 90-day clean-up leave both, as they leave the Terms."""
    from core import vet_authorization_disclaimer as disclaimer

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    past = (datetime.now(timezone.utc) - timedelta(days=retention.DELETED_ACCOUNT_PURGE_DAYS + 1)).isoformat()
    records = {disclaimer.FIELDS[kind]: disclaimer.agreement_record(kind, agreed_at=past, ip=f"203.0.113.{n}")
               for n, kind in enumerate((disclaimer.FULL, disclaimer.SHORT), start=20)}
    assert set(records) == {"emergency_vet_disclaimer_full", "emergency_vet_disclaimer_short"}

    async def check(db):
        user = await _deleted_person(db, "dp-disclaimer")
        await db.users.update_one({"id": "dp-disclaimer"}, {"$set": records})
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        await db.users.update_one({"id": "dp-disclaimer"}, {"$set": {"deleted_at": past}})
        await retention.run_retention_job(db, apply=True, trigger="admin",
                                          actor={"id": "support-1", "role": "super_admin", "full_name": "Support"})
        row = await db.users.find_one({"id": "dp-disclaimer"})
        assert row["retention_purged_at"] and {name: row.get(name) for name in records} == records
        assert all(row[name]["ip"] for name in records)
    run_db(check)


def test_an_invited_by_id_from_an_invitation_stays(monkeypatch):
    """invited_by_id with no invited_via_grant_id beside it was not set by a share's mark (founder 21m), so deletion
    leaves it as it leaves every other field it does not name."""
    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)

    async def check(db):
        user = await _deleted_person(db, "dp-inv")
        await db.users.update_one({"id": "dp-inv"}, {"$set": {"invited_by_id": "manager_x"}})
        await al.anonymize_and_deactivate_user(db, {**user, "invited_by_id": "manager_x"}, performed_by=user)
        assert (await db.users.find_one({"id": "dp-inv"}))["invited_by_id"] == "manager_x"
    run_db(check)


def test_a_share_mark_that_lands_while_the_account_is_deleted_goes_too(monkeypatch):
    """A share's mark (invited_by_id with invited_via_grant_id) written just before the tombstone, after deletion
    began, is still removed: the removal runs after the tombstone, not from an earlier read (#1536)."""
    from motor.motor_asyncio import AsyncIOMotorCollection

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    real = AsyncIOMotorCollection.update_one

    async def mark_lands_first(self, filt, update, *a, **k):
        if self.name == "users" and (update.get("$set") or {}).get("account_status") == "deleted":
            await real(self, {"id": filt.get("id")},
                       {"$set": {"invited_by_id": "owner_x", "invited_via_grant_id": "hlg_race"}})
        return await real(self, filt, update, *a, **k)

    async def check(db):
        user = await _deleted_person(db, "dp-race")
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", mark_lands_first)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", real)
        row = await db.users.find_one({"id": "dp-race"})
        assert row["account_status"] == "deleted"
        assert "invited_by_id" not in row and "invited_via_grant_id" not in row
    run_db(check)


def test_a_failed_mark_removal_stops_nothing_else_and_the_sweep_finishes_it(monkeypatch):
    """When removing a share's mark fails, the deletion records the provider_brought_in step as not ended and every other
    step ends (only that step is recorded), and the hourly sweep removes the mark (independent review on #1536)."""
    from motor.motor_asyncio import AsyncIOMotorCollection

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    real = AsyncIOMotorCollection.update_many

    async def mark_removal_fails(self, filt, update, *a, **k):
        if self.name == "users" and "invited_via_grant_id" in filt:
            raise RuntimeError("synthetic database failure")
        return await real(self, filt, update, *a, **k)

    async def check(db):
        user = await _deleted_person(db, "dp-fail")
        await db.users.update_one({"id": "dp-fail"}, {"$set": {"invited_by_id": "owner_x",
                                                              "invited_via_grant_id": "hlg_fail"}})
        monkeypatch.setattr(AsyncIOMotorCollection, "update_many", mark_removal_fails)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_many", real)
        row = await db.users.find_one({"id": "dp-fail"})
        assert row["account_status"] == "deleted" and row["invited_via_grant_id"] == "hlg_fail"
        assert row["deletion_cleanup_incomplete"] == [al.PROVIDER_BROUGHT_IN_STEP]   # every other step ended
        assert await db.owner_tack_items.count_documents({"owner_user_id": "dp-fail"}) == 0   # another step ended
        await al.finish_removals_of_deleted_accounts(db)
        row = await db.users.find_one({"id": "dp-fail"})
        assert "invited_by_id" not in row and "invited_via_grant_id" not in row
        assert al.PROVIDER_BROUGHT_IN_STEP not in (row.get("deletion_cleanup_incomplete") or [])
    run_db(check)


def test_the_sweep_removes_a_share_mark_left_on_a_deleted_account(monkeypatch):
    """A deleted account whose row still carries a share's mark, with no step recorded as not ended, is still found
    and finished by the hourly sweep; a live account's mark and an invitation's invited_by_id stay."""
    async def check(db):
        await db.users.insert_many([
            {"id": "dp-left", "account_status": "deleted", "invited_by_id": "owner_x", "invited_via_grant_id": "g1"},
            {"id": "dp-live", "account_status": "active", "invited_by_id": "owner_y", "invited_via_grant_id": "g2"},
            {"id": "dp-invite", "account_status": "deleted", "invited_by_id": "manager_z"}])
        await al.finish_removals_of_deleted_accounts(db)
        left, live, invite = [await db.users.find_one({"id": i}) for i in ("dp-left", "dp-live", "dp-invite")]
        assert "invited_by_id" not in left and "invited_via_grant_id" not in left
        assert live["invited_by_id"] == "owner_y" and live["invited_via_grant_id"] == "g2"
        assert invite["invited_by_id"] == "manager_z"
    run_db(check)
