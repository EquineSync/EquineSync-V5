"""FD-2026-09-09-28 — the horse's owner sees everything about their horse.

Founder decision, 10 Sep 2026: owners are always given access to any
document, event, or item related to their horse, and the owner holds the
power over who receives what. These tests pin routes/horse_ledger.py's
owner view through the real router: the composed ledger, history, daily
checks, alerts, and the owner summary are the FULL records, the per-horse
owner-visibility policy no longer narrows them, and the only retained
boundary is platform internals (Stripe-shaped strings are scrubbed).
Also pins the FD-27 fence: a custodian the owner removed gets 404.

Fake DB (the launch-migrations harness, widened with async iteration,
``limit``, list sorts, and upserts for the ledger's reads), no Mongo.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any, Dict, List
from pymongo.results import UpdateResult
from pymongo.errors import DuplicateKeyError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_launch_migrations import _Coll, _DB, _get, _match_value, _set_path  # noqa: E402

from routes.horse_ledger import build_router  # noqa: E402


def _matches(doc, query):
    """Mongo equality, logical filters, and missing-field CAS for this harness."""
    for key, value in (query or {}).items():
        if key == '$and':
            if not all(_matches(doc, part) for part in value): return False
        elif key == '$or':
            if not any(_matches(doc, part) for part in value): return False
        elif isinstance(value, dict) and '$exists' in value:
            current = doc
            exists = True
            for part in key.split('.'):
                if not isinstance(current, dict) or part not in current: exists = False; break
                current = current[part]
            if exists != bool(value['$exists']): return False
            if not _match_value(_get(doc,key), {k:v for k,v in value.items() if k != '$exists'}) and len(value)>1: return False
        elif not _match_value(_get(doc,key),value): return False
    return True


class _RichCursor:
    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows

    def sort(self, field, direction=1):
        keys = field if isinstance(field, list) else [(field, direction)]
        for f, d in reversed(keys):
            self.rows.sort(key=lambda r: str(_get(r, f) if _get(r, f) is not None else ""), reverse=d < 0)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, length=None):
        rows = self.rows if length is None else self.rows[:length]
        return [copy.deepcopy(r) for r in rows]

    def __aiter__(self):
        self._it = iter([copy.deepcopy(r) for r in self.rows])
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration from None


class _RichColl(_Coll):
    async def find_one(self, query, projection=None, *, sort=None, session=None):
        # Read-only Motor options used by the current lesson coverage reader.
        # This fake cannot satisfy an atomic writer's transaction contract.
        assert session is None, "The in-memory fixture does not model transactions"
        cursor = self.find(query, projection)
        if sort:
            cursor = cursor.sort(sort)
        rows = await cursor.to_list(1)
        return rows[0] if rows else None

    async def create_index(self, keys, unique=False, **kwargs):
        if unique:
            indexes = getattr(self, '_unique_indexes', [])
            key = tuple(field for field, _ in keys)
            if key not in indexes: indexes.append(key)
            self._unique_indexes = indexes
        return kwargs.get('name', 'synthetic_index')

    def find(self, query=None, projection=None):
        return _RichCursor([r for r in self.rows if _matches(r, query or {})])

    async def update_one(self, query, update, upsert=False):
        self.db.written.add(self.name)
        for row in self.rows:
            if _matches(row, query or {}):
                for k, v in (update.get("$set") or {}).items():
                    _set_path(row, k, v)
                for k, v in (update.get("$inc") or {}).items():
                    row[k] = (row.get(k) or 0) + v
                return UpdateResult({'n':1,'nModified':1,'ok':1},True)
        if upsert:
            doc = dict(query or {})
            for k, v in (update.get("$setOnInsert") or {}).items():
                _set_path(doc, k, v)
            for k, v in (update.get("$set") or {}).items():
                _set_path(doc, k, v)
            for k, v in (update.get("$inc") or {}).items():
                doc[k] = (doc.get(k) or 0) + v
            for fields in getattr(self,'_unique_indexes',[]):
                if any(all(_get(old,k)==_get(doc,k) for k in fields) for old in self.rows): raise DuplicateKeyError('synthetic unique key conflict')
            self.rows.append(doc)
            return UpdateResult({'n':1,'nModified':0,'upserted':doc.get('id','synthetic'), 'ok':1},True)
        return UpdateResult({'n':0,'nModified':0,'ok':1},True)


class _RichDB(_DB):
    def __getitem__(self, name):
        colls = object.__getattribute__(self, "_colls")
        if name not in colls:
            colls[name] = _RichColl(name, self)
        return colls[name]


OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "olive@x.test"}
OTHER_OWNER = {"id": "owner-2", "role": "horse_owner", "barn_id": "barn-1", "email": "o2@x.test"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test"}
TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test"}
REMOVED_TRAINER = {"id": "trainer-0", "role": "trainer", "barn_id": "barn-1", "email": "t0@x.test"}


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (OWNER, OTHER_OWNER, MANAGER, TRAINER, REMOVED_TRAINER)]
    db.horses.rows.append({
        "id": "h-bella", "barn_id": "barn-1", "name": "Bella", "primary_owner_id": "owner-1",
        "trainer_id": "trainer-1", "microchip_number": "985112004444", "tattoo_number": "T-77",
        "registry_numbers": ["AQHA 1"], "required_staff_experience_level": "advanced",
        "feed_plan": "Soak beet pulp 20 min; bute in evening feed", "turnout_group": "mares-a",
        "behavior_flags": ["kicks"], "training_goals": "Second level by spring", "allergies": ["penicillin"],
        "removed_custodian_user_ids": ["trainer-0"], "listing": {"state": "for_sale"},
    })
    db.horse_care_profiles.rows.append({
        "horse_id": "h-bella", "barn_id": "barn-1",
        "feeding": {"grain_feed_type": "oats", "schedule": [{"time": "07:00", "amount": "2 lb"}],
                    "prep_instructions": "soak 20 min", "staff_only_warnings": "bolts feed"},
        "hay_access": {"access_type": "net", "hay_type": "timothy", "quantity_per_feeding": "2 flakes",
                       "hay_nets": [{"id": "n1"}], "restriction_flags": ["no alfalfa"]},
        "stall_bedding": {"bedding_type": "shavings", "bedding_depth_preference": "deep"},
        "turnout": {"schedule": [{"day": "mon"}], "avoid_list": ["Duke"], "injury_risk_notes": "fence walker"},
        "handling_behavior": {"notes": "bites when girthed", "staff_only_handling": "two handlers"},
        "riding_training": {"discipline": "dressage", "trainer_notes": "tense in the left canter",
                            "exercise_restrictions": "no jumping until vet clears"},
    })
    # A restrictive owner-visibility policy that, before FD-28, narrowed the owner view.
    db.horse_owner_visibility_policy.rows.append({"horse_id": "h-bella", "barn_id": "barn-1",
                                                  "sections": {"feeding": {"allowlist": []}}, "policy_version": 3})
    db.horse_equipment.rows.append({"id": "eq-1", "horse_id": "h-bella", "barn_id": "barn-1", "category": "saddle",
                                    "label": "Custom dressage", "status": "active", "serial": "SN-9"})
    db.horse_provider_assignments.rows.append({"id": "hpa-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                               "category": "farrier", "provider_id": "sp-1", "status": "active",
                                               "next_due_date": "2026-10-01", "notes": "6-week cycle"})
    db.medications.rows.append({"id": "med-1", "horse_id": "h-bella", "barn_id": "barn-1", "name": "Bute", "dosage": "1g", "frequency": "pm",
                                "route": "oral", "prescribing_vet": "Vic", "staff_notes": "hide in applesauce"})
    db.medication_logs.rows.append({"id": "ml-1", "horse_id": "h-bella", "barn_id": "barn-1", "created_at": "2026-09-09T18:00:00+00:00",
                                    "given_by": "groom-1"})
    db.vet_records.rows.append({"id": "vr-1", "horse_id": "h-bella", "barn_id": "barn-1", "title": "Lameness exam", "date": "2026-09-01",
                                "vet_name": "Vic", "findings": "Grade 2/5 LF", "cost": 350})
    db.injuries.rows.append({"id": "inj-1", "horse_id": "h-bella", "barn_id": "barn-1", "title": "LF abscess", "status": "open",
                             "description": "Drained 9/1; poultice daily"})
    db.wellness.rows.append({"id": "w-1", "horse_id": "h-bella", "barn_id": "barn-1", "created_at": "2026-09-08T08:00:00+00:00",
                             "status": "watch", "score": 70, "summary": "off feed", "observer_notes": "dull coat"})
    db.horse_daily_check_logs.rows.append({"id": "dc-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                           "checked_at": "2026-09-09T08:00:00+00:00", "check_type": "am",
                                           "status": "watch", "notes": "not finishing hay"})
    db.horse_ledger_alerts.rows.append({"id": "al-1", "horse_id": "h-bella", "barn_id": "barn-1", "status": "open",
                                        "severity_rank": 2, "last_seen_at": "2026-09-09T08:05:00+00:00",
                                        "title": "Appetite drop"})
    db.service_requests.rows.append({"id": "sr-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                     "source": "owner_care_ledger", "owner_user_id": "owner-1", "status": "new",
                                     "request_type": "farrier", "created_at": "2026-09-09T09:00:00+00:00",
                                     "staff_note": "Book Fay for Friday; owner unaware of cost cus_1234567890abcdef"})
    return db


def _client(db, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def test_owner_ledger_is_the_full_ledger_despite_a_restrictive_policy():
    db = _db()
    r = _client(db, OWNER).get("/api/horse-ledger/h-bella")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["view"] == "owner" and body["owner_visibility"] == "full"
    assert body["owner_visibility_decision"] == "FD-2026-09-09-28" and body["listing"] == "for_sale"
    # Identity: the formerly operator-private fields are the owner's to see.
    ident = body["identity"]
    assert ident["microchip_number"] == "985112004444" and ident["tattoo_number"] == "T-77"
    assert ident["registry_numbers"] == ["AQHA 1"] and ident["required_staff_experience_level"] == "advanced"
    # Care profile: every section, every key, the legacy free text included.
    assert body["feeding"]["structured"]["staff_only_warnings"] == "bolts feed"
    assert body["feeding"]["legacy"] == "Soak beet pulp 20 min; bute in evening feed"
    assert body["hay_access"]["structured"]["restriction_flags"] == ["no alfalfa"]
    assert body["stall_bedding"]["structured"]["bedding_type"] == "shavings"
    assert body["turnout"]["structured"]["injury_risk_notes"] == "fence walker"
    assert body["handling_behavior"]["structured"]["staff_only_handling"] == "two handlers"
    assert body["handling_behavior"]["legacy"] == ["kicks"]
    assert body["riding_training"]["structured"]["trainer_notes"] == "tense in the left canter"
    assert body["riding_training"]["legacy"] == "Second level by spring"
    # Equipment, providers, health, daily checks, alerts: whole rows.
    assert body["equipment"][0]["serial"] == "SN-9"
    assert body["service_providers"][0]["notes"] == "6-week cycle"
    assert body["health"]["medications"][0]["staff_notes"] == "hide in applesauce"
    assert body["health"]["medication_logs_30d"][0]["given_by"] == "groom-1"
    assert body["health"]["vet_records_recent"][0]["findings"] == "Grade 2/5 LF"
    assert body["health"]["injuries_active"][0]["description"].startswith("Drained")
    assert body["health"]["wellness_latest"]["observer_notes"] == "dull coat"
    assert body["daily_checks_recent"][0]["notes"] == "not finishing hay"
    assert body["alerts_open"][0]["title"] == "Appetite drop"
    # Staff see the same thing, labelled staff.
    staff = _client(db, MANAGER).get("/api/horse-ledger/h-bella").json()
    assert staff["view"] == "staff" and staff["owner_visibility"] is None
    for key in ("identity", "feeding", "hay_access", "stall_bedding", "turnout", "handling_behavior",
                "riding_training", "equipment", "service_providers", "health", "daily_checks_recent", "alerts_open"):
        assert staff[key] == body[key], key
    # A horse_owner who does not own the horse still gets nothing.
    assert _client(db, OTHER_OWNER).get("/api/horse-ledger/h-bella").status_code == 404


def test_owner_reads_history_daily_checks_and_alerts():
    db = _db()
    owner = _client(db, OWNER)
    checks = owner.get("/api/horse-ledger/h-bella/daily-checks")
    assert checks.status_code == 200 and checks.json()["items"][0]["notes"] == "not finishing hay"
    alerts = owner.get("/api/horse-ledger/h-bella/alerts")
    assert alerts.status_code == 200 and alerts.json()["items"][0]["title"] == "Appetite drop"
    history = owner.get("/api/horse-ledger/h-bella/history")
    assert history.status_code == 200, history.text
    other = _client(db, OTHER_OWNER)
    for path in ("daily-checks", "alerts", "history"):
        assert other.get(f"/api/horse-ledger/h-bella/{path}").status_code == 404, path


def test_owner_summary_carries_full_sections_and_the_manager_note_on_the_owners_request():
    db = _db()
    r = _client(db, OWNER).get("/api/horse-ledger/h-bella/owner-summary")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["owner_visibility"] == "full" and body["owner_visibility_decision"] == "FD-2026-09-09-28"
    cards = {c["key"]: c for c in body["summary_cards"]}
    assert set(cards) == {"identity", "feeding", "hay_access", "stall_bedding", "turnout", "handling_behavior",
                          "riding_training", "equipment", "health"}
    assert all(c["status"] in ("up_to_date", "not_recorded") for c in cards.values())
    assert not any("staff only" in c["message"] for c in cards.values())
    vs = body["visible_sections"]
    assert vs["identity"]["microchip_number"] == "985112004444"
    assert vs["stall_bedding"]["structured"]["bedding_type"] == "shavings"
    assert vs["handling_behavior"]["structured"]["notes"] == "bites when girthed"
    assert vs["feeding"]["structured"]["prep_instructions"] == "soak 20 min"
    assert vs["equipment"][0]["serial"] == "SN-9"
    assert vs["health"]["medications"][0]["route"] == "oral"
    assert vs["health"]["vet_records_recent"][0]["findings"] == "Grade 2/5 LF"
    assert vs["health"]["wellness_latest"]["observer_notes"] == "dull coat"
    req = body["recent_owner_requests"][0]
    assert req["id"] == "sr-1" and "Book Fay for Friday" in req["staff_note"]
    # The retained boundary: platform internals. A Stripe-shaped id in free
    # text is scrubbed on the way out, for the owner as for staff.
    assert "cus_1234567890abcdef" not in req["staff_note"]
    assert "cus_1234567890abcdef" not in r.text and "[stripe_id_redacted]" in req["staff_note"]


def test_a_removed_custodian_gets_404_on_every_ledger_read():
    db = _db()
    removed = _client(db, REMOVED_TRAINER)
    for path in ("", "/history", "/daily-checks", "/alerts"):
        assert removed.get(f"/api/horse-ledger/h-bella{path}").status_code == 404, path
    assert _client(db, TRAINER).get("/api/horse-ledger/h-bella").status_code == 200


def test_visibility_policy_writes_say_they_no_longer_apply_to_the_owner():
    db = _db()
    r = _client(db, MANAGER).put("/api/horse-ledger/h-bella/owner-visibility-policy",
                                 json={"sections": {"feeding": {"allowlist": ["grain_feed_type"]}}})
    assert r.status_code == 200, r.text
    assert r.json()["applies_to_owner"] is False and r.json()["owner_visibility_decision"] == "FD-2026-09-09-28"
    body = _client(db, OWNER).get("/api/horse-ledger/h-bella").json()
    assert body["feeding"]["structured"]["staff_only_warnings"] == "bolts feed"
