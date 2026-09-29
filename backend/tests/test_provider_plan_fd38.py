"""FD-2026-09-28-38: one Provider plan, invited access free, trial only for
self-initiated provider signups; items 3 to 6 approved but pending."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from core import billing_provisioning as bp  # noqa: E402
from core import provider_entitlements as ent  # noqa: E402
from routes.subscriptions import TRIAL_DAYS, trial_days_for  # noqa: E402


def _plan(code):
    return next(p for p in bp.PLAN_CATALOG if p["tier_code"] == code)


def test_catalogue_has_one_purchasable_provider_plan_and_free_invited_access():
    free, paid = _plan("service_provider_free"), _plan("service_provider_premium")
    assert free["name"] == "Provider invited access" and free["purchasable"] is False and free["monthly_price_cents"] == 0
    assert paid["name"] == "Provider" and paid["purchasable"] is True
    assert paid["monthly_price_cents"] == 1500 and paid["annual_price_cents"] == 17999
    for flag in ("client_notes", "document_uploads", "advanced_reporting", "messaging",
                 "client_invites", "care_reminders", "recurring_invoices", "branded_invoices"):
        assert paid["feature_limits"][flag] is True and free["feature_limits"][flag] is False
    # Invited access keeps what the network needs: profile, granted horses, appointments.
    for flag in ("service_provider_profile", "basic_horse_info", "appointment_scheduling"):
        assert free["feature_limits"][flag] is True


def test_new_items_are_approved_and_pending_until_built():
    for flag in ("client_invites", "care_reminders", "recurring_invoices", "branded_invoices"):
        assert flag in ent.PREMIUM_CAPABILITIES
    # client_invites (both phases) and care_reminders shipped 29 Sep 2026; the other two wait for their slices.
    assert "client_invites" in ent.VERIFIED_CAPABILITIES and "care_reminders" in ent.VERIFIED_CAPABILITIES
    for flag in ("recurring_invoices", "branded_invoices"):
        assert flag not in ent.VERIFIED_CAPABILITIES


def test_trial_rule_self_initiated_gets_14_days_invited_gets_none():
    self_signup = {"id": "u1", "role": "service_provider"}
    invited_new_user = {"id": "u2", "role": "farrier", "via_invite_id": "inv-1"}   # the mark invite acceptance leaves on a new user
    assert trial_days_for(self_signup, "service_provider_premium", 0) == TRIAL_DAYS
    assert trial_days_for(invited_new_user, "service_provider_premium", 0) is None
    assert trial_days_for(self_signup, "service_provider_premium", 0, invited=True) is None   # from the membership read
    # Other plans keep the barn rule only: invited status is irrelevant.
    assert trial_days_for(invited_new_user, "starter_barn", 0) == TRIAL_DAYS
    assert trial_days_for(self_signup, "service_provider_premium", 1) is None


def test_provider_was_invited_reads_the_membership_row_for_an_existing_user():
    import asyncio
    from routes.subscriptions import provider_was_invited

    class _Coll:
        def __init__(self, rows): self.rows = rows
        async def find_one(self, q, proj=None):
            for r in self.rows:
                if r.get("user_id") == q.get("user_id") and r.get("invited_by_id"):
                    return r
            return None

    class _DB:
        def __init__(self, rows): self.account_memberships = _Coll(rows)

    existing_user_who_accepted = {"id": "u3", "role": "veterinarian"}   # user row untouched by acceptance
    db = _DB([{"id": "m1", "user_id": "u3", "invited_by_id": "barn-admin-1"}])
    assert asyncio.run(provider_was_invited(db, existing_user_who_accepted)) is True
    assert asyncio.run(provider_was_invited(_DB([]), existing_user_who_accepted)) is False
    assert asyncio.run(provider_was_invited(_DB([]), {"id": "u4", "via_invite_id": "inv-9"})) is True
