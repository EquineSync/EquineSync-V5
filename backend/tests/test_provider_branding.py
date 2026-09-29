"""FD-2026-09-28-38 item 6: branded invoices and receipts."""
import asyncio
import os
import sys
from datetime import date
from typing import List

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from storage import UploadIntent  # noqa: E402
from core import provider_branding as branding  # noqa: E402
from tests.test_provider_payments import _client, _provider, _owner  # noqa: E402
from tests.test_provider_recurring_invoices import _db, LINES  # noqa: E402


class _Storage:
    def __init__(self):
        self.puts: List[str] = []
        self.reads: List[str] = []
    def name(self): return "stub"
    def prepare_upload(self, *, key, mime, byte_size, ttl_minutes=15):
        self.puts.append(key)
        return UploadIntent(media_id="m1", upload_url=f"https://r2.example/put/{key}", upload_method="PUT",
                            public_url=f"https://cdn.example/{key}", storage_key=key, expires_at="2026-09-29T13:00")
    def prepare_read(self, *, key, ttl_minutes=15):
        self.reads.append(key)
        return f"https://r2.example/get/{key}?sig=short-lived"


@pytest.fixture
def storage(monkeypatch):
    stub = _Storage()
    monkeypatch.setattr("storage.get_provider", lambda: stub)
    monkeypatch.setattr("core.provider_branding.get_provider", lambda: stub)
    return stub


def test_branding_requires_the_plan():
    db = _db(premium=False)
    client, _ = _client(_provider(), db)
    assert client.get("/api/service-provider/branding").status_code == 403
    assert client.put("/api/service-provider/branding", json={"business_name": "Vet Co"}).status_code == 403


def test_provider_sets_names_and_uploads_a_logo(storage, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db()
    client, _ = _client(_provider(), db)
    assert client.get("/api/service-provider/branding").json()["business_name"] is None
    r = client.put("/api/service-provider/branding", json={"business_name": "Bella Vista Equine Vets", "tagline": "Mobile veterinary care", "footer": "DVM 12345 · 555 0100"})
    assert r.status_code == 200 and r.json()["business_name"] == "Bella Vista Equine Vets" and r.json()["logo_url"] is None

    bad = client.post("/api/service-provider/branding/logo/upload-intent", json={"filename": "logo.pdf", "mime_type": "application/pdf", "byte_size": 1000})
    assert bad.status_code == 400
    too_big = client.post("/api/service-provider/branding/logo/upload-intent", json={"filename": "logo.png", "mime_type": "image/png", "byte_size": 3 * 1024 * 1024})
    assert too_big.status_code == 400
    ok = client.post("/api/service-provider/branding/logo/upload-intent", json={"filename": "logo.png", "mime_type": "image/png", "byte_size": 12345})
    assert ok.status_code == 201 and ok.json()["upload"]["upload_method"] == "PUT"
    assert storage.puts and "provider-vet-1/branding" in storage.puts[0]
    assert client.get("/api/service-provider/branding").json()["logo"]["status"] == "pending"
    assert client.get("/api/service-provider/branding").json()["logo_url"] is None   # not until confirmed

    assert client.post("/api/service-provider/branding/logo/confirm", json={"byte_size": 999}).status_code == 409
    done = client.post("/api/service-provider/branding/logo/confirm", json={"byte_size": 12345})
    assert done.status_code == 200 and done.json()["logo"]["status"] == "uploaded" and done.json()["logo_url"].startswith("https://r2.example/get/")
    assert client.delete("/api/service-provider/branding/logo").json()["logo"] is None


def test_invoice_carries_a_branding_snapshot_and_the_owner_reads_it(storage, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db()
    client, _ = _client(_provider(), db)
    client.put("/api/service-provider/branding", json={"business_name": "Bella Vista Equine Vets", "footer": "DVM 12345"})
    client.post("/api/service-provider/branding/logo/upload-intent", json={"filename": "logo.png", "mime_type": "image/png", "byte_size": 100})
    client.post("/api/service-provider/branding/logo/confirm", json={})
    inv = client.post("/api/service-provider/invoices", json={"horse_id": "horse-1", "items": LINES, "due_date": "2026-10-20"}).json()
    row = next(r for r in db.provider_invoices.rows if r["id"] == inv["id"])
    assert row["branding"] == {"business_name": "Bella Vista Equine Vets", "footer": "DVM 12345", "has_logo": True}
    # The owner's notice is signed with the business name.
    assert "Bella Vista Equine Vets" in db.notifications.rows[0]["title"]

    owner, _ = _client(_owner(), db)
    b = owner.get(f"/api/provider-invoices/{inv['id']}/branding").json()
    assert b["display_name"] == "Bella Vista Equine Vets" and b["footer"] == "DVM 12345" and b["logo_url"].startswith("https://r2.example/get/")
    stranger, _ = _client(_owner(id="owner-2"), db)
    assert stranger.get(f"/api/provider-invoices/{inv['id']}/branding").status_code == 404

    # Later branding changes do not rewrite the snapshot; a lapsed plan hides the logo but keeps the names.
    client.put("/api/service-provider/branding", json={"business_name": "Renamed"})
    assert owner.get(f"/api/provider-invoices/{inv['id']}/branding").json()["display_name"] == "Bella Vista Equine Vets"
    db.subscriptions.rows.clear()
    b2 = owner.get(f"/api/provider-invoices/{inv['id']}/branding").json()
    assert b2["display_name"] == "Bella Vista Equine Vets" and b2["logo_url"] is None


def test_off_plan_invoices_carry_no_branding(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db(premium=False)
    client, _ = _client(_provider(), db)
    inv = client.post("/api/service-provider/invoices", json={"horse_id": "horse-1", "items": LINES}).json()
    row = next(r for r in db.provider_invoices.rows if r["id"] == inv["id"])
    assert "branding" not in row
    owner, _ = _client(_owner(), db)
    assert owner.get(f"/api/provider-invoices/{inv['id']}/branding").json() == {"display_name": "Dr. Vet", "tagline": None, "footer": None, "logo_url": None}


def test_recurring_invoice_carries_the_snapshot(storage, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db()
    client, _ = _client(_provider(), db)
    client.put("/api/service-provider/branding", json={"business_name": "Bella Vista Equine Vets"})
    client.post("/api/service-provider/recurring-invoices", json={"horse_id": "horse-1", "items": LINES, "cadence": "monthly", "day_of_month": 5, "start_date": "2026-10-01"})
    from routes.service_provider_payments import build_router
    async def gcu(): return None
    asyncio.run(build_router(db=db, get_current_user=gcu).run_invoice_automation(date(2026, 10, 5)))
    assert db.provider_invoices.rows[0]["branding"]["business_name"] == "Bella Vista Equine Vets"
