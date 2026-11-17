"""G1 close-out A6: the trainer-package API (PR #26) has a front end. Source
pins; the repository has no JavaScript test runner.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONT = ROOT / "frontend" / "src"


def _read(rel: str) -> str:
    return (FRONT / rel).read_text(encoding="utf-8")


def test_trainer_side_publishes_and_lists_packages_and_sales():
    src = _read("components/TrainerPackagesPanel.jsx")
    assert 'api.get("/trainer/packages", requestConfig)' in src and 'api.get("/trainer/package-purchases", requestConfig)' in src
    assert 'adapter: "trainer_package"' in src and 'editor.execute("create",' in src
    for field in ("name", "description", "price", "lesson_credits"):
        assert f"{field}" in src
    lessons = _read("pages/Lessons.jsx")
    assert 'import TrainerPackagesPanel from "../components/TrainerPackagesPanel";' in lessons
    assert '{isTrainer && <TrainerPackagesPanel' in lessons


def test_owner_side_browses_buys_through_checkout_and_shows_credits():
    src = _read("components/TrainerPackagesShop.jsx")
    assert 'api.get("/trainer-packages")' in src and 'api.get("/trainer-package-purchases")' in src
    # FD-2026-09-27-37 clause 7.1: the rail is chosen in our UI and sent with
    # the purchase; the API lists which rails are offered.
    # FF-14-R006 (CodeRabbit, 16 Nov): the expiry terms the shop showed go with the purchase; the API refuses
    # expiring terms the buyer was not shown, and the shop then reloads the packages so the buyer sees them.
    assert ("api.post(`/trainer-packages/${pkg.id}/purchase`, { rider_id: riderId, payment_rail: chosenRail || \"card\","
            " credit_expiry_seen: pkg.credit_expiry ?? null })") in src
    assert "if (err?.response?.status === 409) load();" in src
    assert 'api.get("/trainer-packages/payment-options")' in src
    assert "window.location.assign(data.url)" in src  # Stripe Checkout, hosted; no card data in the app
    assert "Nothing was charged." in src  # refusals (guardian, onboarding, live flag) are shown as returned
    portal = _read("pages/OwnerPortal.jsx")
    assert 'import TrainerPackagesShop from "../components/TrainerPackagesShop";' in portal
    # F-25-6 (2 Oct 2026): the shop shows for payers, owners and parents, and
    # never for a minor account; it also has its own page on the menu.
    assert "{isPayer && <TrainerPackagesShop" in portal
    assert "const isPayer = isBillingPayer(user)" in portal


def test_checkout_return_route_matches_the_api_success_url():
    app = _read("App.js")
    assert '<Route path="/billing/trainer-packages/:purchaseId" element={permit(<TrainerPackagePurchase />, BN17D_DIRECT_ROUTE_ROLES.checkoutReturn)} />' in app
    page = _read("pages/TrainerPackagePurchase.jsx")
    assert 'params.get("paid") === "1"' in page
    api_src = (ROOT / "backend" / "routes" / "trainer_billing_packages.py").read_text(encoding="utf-8")
    assert '/billing/trainer-packages/{purchase_id}?paid=1' in api_src
