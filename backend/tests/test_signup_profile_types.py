"""FD-2026-09-09-30 — the public sign-up profile types.

Founder decision, 10 Sep 2026: the selector offers thirteen profile types
in a fixed order; facility owners and managers pick the services they
offer (each lesson option listing disciplines); providers are typed with a
specify option; riders over 18 and parents or guardians sign up publicly
into the limited-trial posture with the facility name, point of contact,
facility or trainer phone, and city and state. These tests pin
core/signup_profile_types.py and the public ``/auth/signup`` route through
the real auth router, and the pages that mirror the list.

Fake DB (the repo's in-process auth harness), no Mongo, no network.
"""
from __future__ import annotations

from _signup_fixtures import presented_versions

import os
import re
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_minor_account_policy import _Collection, _FakeDB, _age_birthdate  # noqa: E402

from core import limited_trial as lt  # noqa: E402
from core import signup_profile_types as pt  # noqa: E402
from core import signup_requirements as rules  # noqa: E402
from routes.auth import MARKETPLACE_ROLES, build_router as build_auth_router  # noqa: E402

BASE = {**presented_versions(), "email": "who@example.com", "password": "longenough1", "full_name": "Who Ever",
        "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True}
FACILITY_CONTACT = {"facility_name": "Willow Barn", "facility_point_of_contact": "Mo Manager",
                    "facility_or_trainer_phone": "555-0199", "facility_city": "Lexington", "facility_state": "KY"}
DECIDED = {
    "horse_owner": {"horse_name": "Bella", "horse_relationship": "owner"},
    "horse_trainer": {"display_name": "Tess Training", "facility_affiliation": "Independent",
                      "service_area": "Lexington", "role_type": "independent"},
    "horse_trainer_lesson_program": {"display_name": "Tess Training", "facility_affiliation": "Willow Barn",
                                     "service_area": "Lexington", "role_type": "facility_trainer",
                                     "lesson_disciplines_taught": "Hunter/Jumper, Dressage"},
    "equine_facility_owner": {"facility_name": "Willow Barn", "facility_address": "1 Barn Lane, Lexington, KY",
                              "facility_services": ["boarding", "riding_lessons_english"],
                              "lesson_disciplines_english": "Dressage, Hunter"},
    "equine_facility_manager": {"facility_name": "Willow Barn", "facility_address": "1 Barn Lane, Lexington, KY",
                                "facility_services": ["training"]},
    "veterinarian_equine_health_professional": {"billing_identity": "business", "service_area": "Central KY",
                                                "credential_license": "KY-VET-1"},
    "farrier": {"billing_identity": "individual", "service_area": "Central KY", "credential_license": "KY-FAR-1"},
    "bodyworker": {"billing_identity": "individual", "service_area": "Central KY"},
    "other_equine_service_provider": {"billing_identity": "business", "service_area": "Central KY",
                                      "provider_type_detail": "Hauling"},
    "rider_lesson_participant": dict(FACILITY_CONTACT),
    "parent_guardian_of_rider": dict(FACILITY_CONTACT),
    "prospective_horse_owner": {"ownership_interest": "A schoolmaster for second level"},
    "other": {"connection_description": "Equine photographer"},
}


class _DB(_FakeDB):
    def __getattr__(self, name):
        coll = _Collection([])
        setattr(self, name, coll)
        return coll


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _client():
    db = _DB()
    app = FastAPI()
    app.include_router(build_auth_router(db), prefix="/api")
    return TestClient(app), db


def _post(client, profile_type, **over):
    body = {**BASE, "profile_type": profile_type, "profile": dict(DECIDED[profile_type])}
    if pt.get(profile_type).requires_birthdate:
        body["birthdate"] = _age_birthdate(30)
    profile = dict(body["profile"])
    profile.update(over.pop("profile", {}))
    body["profile"] = profile
    body.update(over)
    return client.post("/api/auth/signup", json=body)


def _detail(resp):
    return resp.json()["detail"]


# ---------------------------------------------------------------------------
# The rule, as data
# ---------------------------------------------------------------------------

def test_the_thirteen_profile_types_in_the_founders_order_and_their_roles():
    assert pt.PROFILE_TYPE_IDS == (
        "horse_owner", "horse_trainer", "horse_trainer_lesson_program", "equine_facility_owner",
        "equine_facility_manager", "veterinarian_equine_health_professional", "farrier", "bodyworker",
        "other_equine_service_provider", "rider_lesson_participant", "parent_guardian_of_rider",
        "prospective_horse_owner", "other",
    )
    assert [p.label for p in pt.PROFILE_TYPES] == [
        "Horse Owner", "Horse Trainer", "Horse Trainer with Rider Lesson Program", "Equine Facility Owner",
        "Equine Facility Manager", "Veterinarian / Equine Health Professional", "Farrier", "Bodyworker",
        "Other Equine Service Provider", "Rider / Lesson Program Participant (Over 18)",
        "Parent / Guardian of Rider", "Prospective Horse Owner", "Other",
    ]
    roles = {p.id: p.role for p in pt.PROFILE_TYPES}
    assert roles["horse_trainer"] == roles["horse_trainer_lesson_program"] == "trainer"
    assert roles["equine_facility_owner"] == roles["equine_facility_manager"] == "barn_owner"
    assert {roles[k] for k in ("veterinarian_equine_health_professional", "farrier", "bodyworker",
                               "other_equine_service_provider")} == {"service_provider"}
    assert roles["rider_lesson_participant"] == "rider" and roles["parent_guardian_of_rider"] == "parent"
    assert roles["prospective_horse_owner"] == roles["other"] == "horse_owner"
    limited = {p.id for p in pt.PROFILE_TYPES if p.posture == pt.POSTURE_LIMITED_TRIAL}
    assert limited == {"rider_lesson_participant", "parent_guardian_of_rider", "prospective_horse_owner", "other"}
    # The facility service vocabulary and which options ask for disciplines.
    assert pt.FACILITY_SERVICE_KEYS == ("boarding", "training", "breeding", "riding_lessons_western",
                                        "riding_lessons_english", "riding_lessons_combination", "other", "combination")
    assert pt.LESSON_SERVICE_KEYS == ("riding_lessons_western", "riding_lessons_english", "riding_lessons_combination")
    assert [n for n, _ in pt.FACILITY_CONTACT_FIELDS] == ["facility_name", "facility_point_of_contact",
                                                            "facility_or_trainer_phone", "facility_city", "facility_state"]
    assert "parent" in MARKETPLACE_ROLES
    catalog = pt.catalog()
    assert [c["id"] for c in catalog] == list(pt.PROFILE_TYPE_IDS)
    assert catalog[3]["facility_services"][3]["asks_disciplines"] is True
    assert pt.ids_in_order(["horse_owner", "farrier", "other"]) and not pt.ids_in_order(["farrier", "horse_owner"])


def test_the_catalog_is_public():
    client, _ = _client()
    r = client.get("/api/auth/signup/profile-types")
    assert r.status_code == 200
    assert [p["id"] for p in r.json()["profile_types"]] == list(pt.PROFILE_TYPE_IDS)
    assert r.json()["decision"] == "FD-2026-09-09-30"


# ---------------------------------------------------------------------------
# Every type accepts its decided shape and stores what the type fixes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile_type", pt.PROFILE_TYPE_IDS)
def test_each_profile_type_accepts_the_decided_shape_and_stores_its_role_and_path(profile_type):
    client, db = _client()
    r = _post(client, profile_type)
    assert r.status_code == 200, (profile_type, r.text)
    row = db.users.rows[-1]
    ptype = pt.get(profile_type)
    assert row["role"] == ptype.role and row["profile_type"] == profile_type
    assert row["enrollment_path"] == ptype.enrollment_path
    assert row["signup_consent"]["terms_version"] == rules.TERMS_VERSION
    for key, value in ptype.fixed_profile.items():
        assert row["profile"][key] == value, key
    if ptype.posture == pt.POSTURE_LIMITED_TRIAL:
        assert row["limited_trial_expires_at"], "limited types enter the seven-day trial"
        assert lt.is_limited_trial_account(row)
        assert row["role_status"] == "active"
    else:
        assert row["limited_trial_expires_at"] is None and not lt.is_limited_trial_account(row)


def test_the_type_fixes_the_role_and_a_conflicting_role_is_refused():
    client, db = _client()
    assert _post(client, "farrier", role="horse_owner").status_code == 400
    r = _post(client, "farrier", role="service_provider")
    assert r.status_code == 200 and db.users.rows[-1]["profile"]["provider_type"] == "farrier"
    # The client cannot re-type the provider or the facility role.
    client, db = _client()
    _post(client, "bodyworker", profile={"provider_type": "veterinarian"})
    assert db.users.rows[-1]["profile"]["provider_type"] == "bodyworker"
    client, db = _client()
    _post(client, "equine_facility_manager", profile={"facility_role": "owner"})
    assert db.users.rows[-1]["profile"]["facility_role"] == "manager"
    r = client.post("/api/auth/signup", json={**BASE, "profile_type": "astronaut"})
    assert r.status_code == 400 and _detail(r)["code"] == "unknown_profile_type"


# ---------------------------------------------------------------------------
# Required fields per type
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile_type", pt.PROFILE_TYPE_IDS)
def test_a_thin_body_is_refused_with_every_missing_field_named(profile_type):
    client, db = _client()
    ptype = pt.get(profile_type)
    body = {"email": "thin@example.com", "password": "longenough1", "full_name": "Thin", "profile_type": profile_type}
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 422, (profile_type, r.text)
    d = _detail(r)
    assert d["code"] == "signup_fields_required"
    for common in ("phone", "country", "state", "accept_terms", "accept_privacy"):
        assert common in d["missing"], (profile_type, common)
    for name, _label in ptype.required_profile:
        assert name in d["missing"], (profile_type, name)
    for name, _label, _allowed in rules.PROFILE_REQUIRED.get(ptype.role, ()):
        if name in ptype.waives_role_fields or name in ptype.fixed_profile:
            assert name not in d["missing"], (profile_type, name)
        else:
            assert name in d["missing"], (profile_type, name)
    if ptype.facility_services:
        assert "facility_services" in d["missing"]
    if ptype.requires_birthdate:
        assert "birthdate" in d["missing"]
    assert db.users.rows == []


def test_facility_services_are_a_closed_list_and_lesson_options_need_disciplines():
    client, db = _client()
    r = _post(client, "equine_facility_owner", profile={"facility_services": ["boarding", "sky_diving"]})
    assert r.status_code == 422 and "facility_services" in _detail(r)["invalid"]
    r = _post(client, "equine_facility_owner",
              profile={"facility_services": ["riding_lessons_western", "riding_lessons_combination"],
                       "lesson_disciplines_english": "irrelevant"})
    assert r.status_code == 422
    assert set(_detail(r)["missing"]) == {"lesson_disciplines_western", "lesson_disciplines_combination"}
    r = _post(client, "equine_facility_owner", profile={"facility_services": ["other"]})
    assert r.status_code == 422 and _detail(r)["missing"] == ["facility_services_other"]
    r = _post(client, "equine_facility_owner",
              profile={"facility_services": ["breeding", "riding_lessons_western", "other", "combination"],
                       "lesson_disciplines_western": "Reining, Cutting", "facility_services_other": "Rehab"})
    assert r.status_code == 200, r.text
    prof = db.users.rows[-1]["profile"]
    assert prof["facility_services"] == ["breeding", "riding_lessons_western", "other", "combination"]
    assert prof["lesson_disciplines_western"] == ["Reining", "Cutting"]
    assert prof["facility_services_other"] == "Rehab" and prof["facility_role"] == "owner"


def test_other_provider_must_specify_and_licensed_types_need_their_credential():
    client, _ = _client()
    r = _post(client, "other_equine_service_provider", profile={"provider_type_detail": ""})
    assert r.status_code == 422 and _detail(r)["missing"] == ["provider_type_detail"]
    r = _post(client, "veterinarian_equine_health_professional", profile={"credential_license": ""})
    assert r.status_code == 422 and _detail(r)["missing"] == ["credential_license"]
    r = _post(client, "farrier", profile={"credential_license": " "})
    assert r.status_code == 422 and "credential_license" in _detail(r)["missing"]
    client, db = _client()
    assert _post(client, "bodyworker").status_code == 200  # no credential required
    assert db.users.rows[-1]["profile"]["provider_type"] == "bodyworker"
    assert db.users.rows[-1]["role_status"] == "active"  # no sign-up is held for review (founder, 12 Nov 2026)


def test_trainer_with_lesson_program_lists_disciplines_and_is_flagged():
    client, db = _client()
    r = _post(client, "horse_trainer_lesson_program", profile={"lesson_disciplines_taught": ""})
    assert r.status_code == 422 and _detail(r)["missing"] == ["lesson_disciplines_taught"]
    assert _post(client, "horse_trainer_lesson_program").status_code == 200
    assert db.users.rows[-1]["profile"]["lesson_program"] is True
    assert db.users.rows[-1]["profile"]["lesson_disciplines_taught"] == "Hunter/Jumper, Dressage"
    assert _post(client, "horse_trainer", email="t2@example.com").status_code == 200
    assert db.users.rows[-1]["profile"]["lesson_program"] is False


# ---------------------------------------------------------------------------
# Riders over 18 and guardians: public, limited trial, facility contact
# ---------------------------------------------------------------------------

def test_rider_over_18_signs_up_into_the_limited_trial_with_the_facility_contact():
    client, db = _client()
    thin = {**BASE, "profile_type": "rider_lesson_participant", "birthdate": _age_birthdate(30),
            "profile": {"facility_name": "Willow Barn"}}
    r = client.post("/api/auth/signup", json=thin)
    assert r.status_code == 422
    assert set(_detail(r)["missing"]) == {"facility_point_of_contact", "facility_or_trainer_phone",
                                          "facility_city", "facility_state"}
    r = _post(client, "rider_lesson_participant", birthdate=None)
    assert r.status_code == 422 and "birthdate" in _detail(r)["missing"]
    r = _post(client, "rider_lesson_participant", birthdate=_age_birthdate(16))
    assert r.status_code == 403  # the 6 Sep age gate: not over 18, no self-service account
    r = _post(client, "rider_lesson_participant")
    assert r.status_code == 200, r.text
    row = db.users.rows[-1]
    assert row["role"] == "rider" and row["enrollment_path"] == "limited_trial_rider"
    assert row["minor_status"] == "adult" and row["limited_trial_expires_at"]
    assert row["profile"]["facility_point_of_contact"] == "Mo Manager"
    state = lt.limited_trial_state(row, converted=False)
    assert state["limited"] is True and state["horse_cap"] == 1 and not state["expired"]


def test_parent_guardian_signs_up_publicly_into_the_limited_trial():
    client, db = _client()
    r = _post(client, "parent_guardian_of_rider", profile={"facility_city": ""})
    assert r.status_code == 422 and _detail(r)["missing"] == ["facility_city"]
    r = _post(client, "parent_guardian_of_rider")
    assert r.status_code == 200, r.text
    row = db.users.rows[-1]
    assert row["role"] == "parent" and row["enrollment_path"] == "limited_trial_guardian"
    assert row["limited_trial_expires_at"] and row["role_status"] == "active"
    assert row["birthdate"] is None  # guardians are adults by definition


def test_prospective_owner_and_other_need_no_horse_and_enter_the_limited_trial():
    client, db = _client()
    r = _post(client, "prospective_horse_owner")
    assert r.status_code == 200, r.text
    row = db.users.rows[-1]
    assert row["role"] == "horse_owner" and "horse_name" not in row["profile"]
    assert row["enrollment_path"] == "limited_trial_prospective_owner" and lt.is_limited_trial_account(row)
    r = _post(client, "other", email="o@example.com", profile={"connection_description": ""})
    assert r.status_code == 422 and _detail(r)["missing"] == ["connection_description"]
    r = _post(client, "other", email="o@example.com")
    assert r.status_code == 200 and db.users.rows[-1]["enrollment_path"] == "limited_trial_other"


def test_the_limited_trial_rule_knows_every_limited_path_and_only_its_role():
    assert set(lt.LIMITED_TRIAL_PATHS) == {"limited_individual_owner_trial", "limited_trial_rider",
                                           "limited_trial_guardian", "limited_trial_prospective_owner",
                                           "limited_trial_other"}
    assert lt.is_limited_trial_path("limited_trial_rider", "rider")
    assert not lt.is_limited_trial_path("limited_trial_rider", "horse_owner")
    assert lt.is_limited_trial_path("limited_trial_guardian", "parent")
    assert lt.is_limited_trial_path("limited_individual_owner_trial", "horse_owner")
    assert not lt.is_limited_trial_path("limited_individual_owner_trial", "rider")
    assert not lt.is_limited_trial_path("individual_horse_owner", "horse_owner")
    for p in pt.PROFILE_TYPES:
        assert lt.is_limited_trial_path(p.enrollment_path, p.role) == (p.posture == pt.POSTURE_LIMITED_TRIAL), p.id


# ---------------------------------------------------------------------------
# The pre-FD-30 request shape still works
# ---------------------------------------------------------------------------

def test_a_request_without_a_profile_type_keeps_the_fd06_behaviour():
    client, db = _client()
    r = client.post("/api/auth/signup", json={**BASE, "role": "horse_owner",
                                              "profile": {"horse_name": "Bella", "horse_relationship": "owner"}})
    assert r.status_code == 200 and db.users.rows[-1]["profile_type"] is None
    assert db.users.rows[-1]["enrollment_path"] is None
    r = client.post("/api/auth/signup", json={**BASE, "email": "r@example.com", "role": "rider",
                                              "birthdate": _age_birthdate(30)})
    assert r.status_code == 200 and db.users.rows[-1]["limited_trial_expires_at"] is None


# ---------------------------------------------------------------------------
# The pages mirror the list
# ---------------------------------------------------------------------------

def test_the_selector_and_the_signup_page_carry_the_thirteen_types_in_order():
    paths = (ROOT / "frontend" / "src" / "lib" / "enrollmentPaths.js").read_text(encoding="utf-8")
    ids = re.findall(r'^\s+id: "([a-z_]+)",$', paths.split("export const PROFILE_TYPES")[1].split("export const ENROLLMENT_PATHS")[0], re.M)
    assert ids == list(pt.PROFILE_TYPE_IDS)
    for p in pt.PROFILE_TYPES:
        assert f'label: "{p.label}"' in paths, p.label
        assert f'signupPath: path("{p.id}", "{p.role}")' in paths, p.id
        assert f'enrollmentPath: "{p.enrollment_path}"' in paths, p.id
    enrollment = (ROOT / "frontend" / "src" / "pages" / "Enrollment.jsx").read_text(encoding="utf-8")
    assert "ENROLLMENT_PATHS.map" in enrollment and "data-profile-type-order" in enrollment
    assert "Riders over 18 and parents or guardians have their own profile types above" in enrollment
    signup = (ROOT / "frontend" / "src" / "pages" / "Signup.jsx").read_text(encoding="utf-8")
    assert 'params.get("profile_type")' in signup and "profile_type: profileType?.id || null" in signup
    for key in ("facility_services", "lesson_disciplines_taught", "provider_type_detail", "ownership_interest",
                "connection_description"):
        assert key in signup, key
    assert 'data-testid="signup-facility-services"' in signup and 'data-testid="signup-birthdate"' in signup
    assert "FACILITY_CONTACT_FIELDS" in signup and "requiresDecidedFields = REQUIRED_PATH_ROLES.has(form.role) || !!profileType" in signup
    assert 'id: "parent"' in signup
    landing = (ROOT / "frontend" / "src" / "pages" / "Landing.jsx").read_text(encoding="utf-8")
    assert "riders over 18, parents and guardians" in landing and "Staff accounts remain invitation-based" in landing
    assert "profile_type=horse_owner" in landing
