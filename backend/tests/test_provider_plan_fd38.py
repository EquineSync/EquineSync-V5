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


def test_new_items_are_approved_but_pending_verification():
    for flag in ("client_invites", "care_reminders", "recurring_invoices", "branded_invoices"):
        assert flag in ent.PREMIUM_CAPABILITIES
        assert flag not in ent.VERIFIED_CAPABILITIES


def test_trial_rule_self_initiated_gets_14_days_invited_gets_none():
    self_signup = {"id": "u1", "role": "service_provider"}
    invited = {"id": "u2", "role": "farrier", "invited_by_id": "barn-owner-1"}
    assert trial_days_for(self_signup, "service_provider_premium", 0) == TRIAL_DAYS
    assert trial_days_for(invited, "service_provider_premium", 0) is None
    # Other plans keep the barn rule only: invited status is irrelevant.
    assert trial_days_for(invited, "starter_barn", 0) == TRIAL_DAYS
    assert trial_days_for(self_signup, "service_provider_premium", 1) is None
