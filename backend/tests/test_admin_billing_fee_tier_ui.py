"""FD39 retires fee-tier controls while preserving old billing records."""
from pathlib import Path
from core import platform_service_fee as psf
ROOT = Path(__file__).resolve().parents[2]


def test_retired_fee_tiers_are_not_active_admin_controls():
    src = (ROOT / 'frontend/src/pages/admin/AdminBilling.jsx').read_text()
    assert 'FeeTiersTab' not in src and 'label: "Fee tiers"' not in src
    assert '/fee-tier' not in src
    # The historic policy remains available to interpret old payments/refunds.
    assert (ROOT / 'backend/core/provider_payments.py').exists()


def test_current_surface_schedule_replaces_tiers_and_caps():
    assert psf.RATE_BPS[psf.SURFACE_PROVIDER_INVOICES] == 600
    assert psf.RATE_BPS[psf.SURFACE_BARN_INVOICES] == 500
    assert psf.RATE_BPS[psf.SURFACE_TRAINER_AGREEMENT_INVOICES] == 700
    assert psf.pricing(psf.SURFACE_PROVIDER_INVOICES, 1000000)['platform_service_fee_cents'] == 60000
    assert psf.pricing(psf.SURFACE_PROVIDER_INVOICES, 100)['platform_service_fee_cents'] == 200
