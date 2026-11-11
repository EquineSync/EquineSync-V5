"""Synthetic current-authority tests for Horse Passport export previews."""

import pytest


class _PreviewCursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length=None):
        from copy import deepcopy
        return deepcopy(self.rows if length is None else self.rows[:length])


class _PreviewCollection:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def _rows(self, query):
        def matches(row):
            for key, value in query.items():
                if isinstance(value, dict) and "$ne" in value:
                    if row.get(key) == value["$ne"]:
                        return False
                elif isinstance(value, dict) and "$in" in value:
                    if row.get(key) not in value["$in"]:
                        return False
                elif row.get(key) != value:
                    return False
            return True
        self.store.reads.append(self.name)
        if self.store.failed_collection == self.name:
            raise RuntimeError("Synthetic source unavailable")
        return [row for row in self.store.rows.get(self.name, []) if matches(row)]

    async def find_one(self, query, projection=None):
        from copy import deepcopy
        rows = self._rows(query)
        return deepcopy(rows[0]) if rows else None

    def find(self, query, projection=None):
        return _PreviewCursor(self._rows(query))

    def __getattr__(self, operation):
        def unexpected(*args, **kwargs):
            self.store.writes.append((self.name, operation))
            raise AssertionError("Preview attempted an unexpected store operation")
        return unexpected


class _PreviewStore:
    def __init__(self):
        self.reads, self.writes = [], []
        self.failed_collection = None
        self.rows = {
            "horses": [{
                "id": "preview-horse", "barn_id": "source",
                "name": "Preview horse", "owner_id": "owner",
                "primary_owner_id": "owner", "secondary_owner_ids": ["co-owner"],
                "microchip": "PRIVATE-ID", "removed_custodian_user_ids": [],
            }],
            "horse_transfer_requests": [{
                "id": "preview-transfer", "horse_id": "preview-horse",
                "status": "pending_acceptance",
                "policy_version": "horse-passport-transfer-v1",
                "from_owner_user_id": "owner", "to_owner_user_id": "recipient",
                "created_by_user_id": "owner",
                "source_barn_id": "source", "destination_barn_id": "destination",
                "categories": ["identity_public", "ownership_record", "care_summary"],
            }],
            "horse_care_profiles": [{
                "horse_id": "preview-horse", "barn_id": "source",
                "feeding": {
                    "grain_feed_type": "Balancer",
                    "staff_only_warnings": "PRIVATE-STAFF",
                    "schedule": [{"time": "07:00", "staff_note": "PRIVATE-SCHEDULE"}],
                },
                "handling_behavior": {"notes": "PRIVATE-HANDLING"},
            }],
            "horse_owner_visibility_policy": [{
                "horse_id": "preview-horse", "barn_id": "source",
                "sections": {
                    "feeding": {"allowlist": ["grain_feed_type"]},
                    "turnout": {"allowlist": []}, "equipment": {"allowlist": []},
                },
            }],
            "horse_equipment": [{
                "horse_id": "preview-horse", "barn_id": "source",
                "status": "active", "category": "saddle", "label": "PRIVATE-EQUIPMENT",
            }],
        }

    def __getitem__(self, name):
        return _PreviewCollection(self, name)

    def __getattr__(self, name):
        return self[name]


@pytest.fixture
def preview_case(monkeypatch):
    import asyncio
    from copy import deepcopy
    from types import SimpleNamespace
    from fastapi.security import HTTPAuthorizationCredentials
    from starlette.requests import Request
    from routes import horse_transfers

    state = SimpleNamespace(
        db=_PreviewStore(), actor={"id": "owner", "role": "horse_owner", "barn_id": "source"},
        refresh_error=None, after_summary=None, summary_calls=0, auth_calls=0,
    )
    state.request = Request({"type": "http", "method": "GET", "path": "/api/horse-transfers/preview-transfer/export-preview", "headers": []})
    state.creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="synthetic-preview")
    real_summary = horse_transfers.build_owner_safe_transfer_care_summary

    async def summary(db, horse):
        state.summary_calls += 1
        result = await real_summary(db, horse)
        if state.after_summary:
            state.after_summary()
        return result

    async def current_user(*, creds, request):
        # The real authentication dependency owns session/membership policy.
        # This seam proves that its fresh result or refusal is used, not that
        # synthetic actors have passed real token or normal-login validation.
        assert creds is state.creds and request is state.request
        state.auth_calls += 1
        if state.refresh_error:
            raise state.refresh_error
        return deepcopy(state.actor)

    monkeypatch.setattr(horse_transfers, "build_owner_safe_transfer_care_summary", summary)
    router = horse_transfers.build_router(
        db=state.db, get_current_user=current_user, new_id=lambda: "unused"
    )
    endpoint = next(route.endpoint for route in router.routes if route.path == "/horse-transfers/{transfer_id}/export-preview")

    def preview():
        return asyncio.run(endpoint(
            "preview-transfer", state.request, deepcopy(state.actor), state.creds
        ))

    state.preview = preview
    state.horse = state.db.rows["horses"][0]
    state.transfer = state.db.rows["horse_transfer_requests"][0]
    yield state
    assert state.db.writes == []


@pytest.mark.parametrize("actor", [
    {"id": "owner", "role": "horse_owner", "barn_id": "source"},
    {"id": "co-owner", "role": "horse_owner", "barn_id": "source"},
    {"id": "manager", "role": "barn_manager", "barn_id": "source"},
    {"id": "admin", "role": "admin", "barn_id": "source"},
    {"id": "member-manager", "role": "barn_manager", "barn_id": "source",
     "home_role": "horse_owner", "home_barn_id": "elsewhere", "active_membership_id": "membership-source"},
])
def test_preview_current_authority_permitted_and_owner_safe(preview_case, actor):
    from copy import deepcopy
    case = preview_case
    case.actor = actor
    before = deepcopy(case.db.rows)
    first = case.preview()
    assert case.preview() == first
    assert case.auth_calls == case.summary_calls == 2
    assert first["policy_version"] == "horse-passport-transfer-v1"
    assert first["identity_public"]["id"] == "preview-horse"
    assert first["care_summary"]["feeding"]["structured"] == {"grain_feed_type": "Balancer"}
    assert first["care_summary"]["equipment"] == []
    assert "PRIVATE-" not in str(first)
    assert case.db.rows == before


@pytest.mark.parametrize("field,value", [("owner_user_id", "named"), ("owner_user_ids", ["named"])])
def test_preview_admits_an_owner_named_in_any_field(preview_case, field, value):
    case = preview_case
    case.actor = {"id": "named", "role": "horse_owner", "barn_id": "source"}
    case.horse[field] = value
    assert case.preview()["identity_public"]["id"] == "preview-horse"


@pytest.mark.parametrize("actor", [
    {"id": "recipient", "role": "horse_owner", "barn_id": "destination"},
    {"id": "recipient", "role": "horse_owner", "barn_id": "source"},
    {"id": "former-creator", "role": "horse_owner", "barn_id": "source"},
    {"id": "unrelated", "role": "horse_owner", "barn_id": "source"},
    {"id": "manager", "role": "barn_manager", "barn_id": "destination"},
    {"id": "owner", "role": "horse_owner", "barn_id": "destination"},
    {"id": "platform", "platform_role": "super_admin", "role": "horse_owner", "barn_id": "source"},
    {"id": "home-manager", "role": "horse_owner", "barn_id": "source",
     "home_role": "barn_manager", "home_barn_id": "elsewhere", "active_membership_id": "membership-source"},
])
def test_preview_current_authority_history_or_wrong_context_is_not_a_grant(preview_case, actor):
    from fastapi import HTTPException
    case = preview_case
    case.actor = actor
    case.transfer["created_by_user_id"] = "former-creator"
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert (error.value.status_code, error.value.detail) == (404, "Transfer request not found.")
    assert case.summary_calls == case.auth_calls == 0


@pytest.mark.parametrize("change", [
    ("transfer", "status", "accepted"),
    ("transfer", "status", "canceled"),
    ("transfer", "status", "unexpected"),
    ("transfer", "status", None),
    ("transfer", "horse_id", "missing"),
    ("transfer", "from_owner_user_id", "former-owner"),
    ("transfer", "source_barn_id", None),
    ("transfer", "policy_version", "unknown-policy"),
    ("transfer", "categories", ["care_summary", "messages"]),
    ("transfer", "categories", []),
    ("horse", "barn_id", "destination"),
    ("horse", "primary_owner_id", "new-owner"),
])
def test_preview_current_authority_stale_or_ineligible_request_is_denied(preview_case, change):
    from fastapi import HTTPException
    case = preview_case
    target, key, value = change
    getattr(case, target)[key] = value
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404
    assert case.summary_calls == case.auth_calls == 0


@pytest.mark.parametrize("status", ["owner_approved", "barn_approved", "pending_acceptance"])
def test_preview_current_authority_active_states_and_selected_categories(preview_case, status):
    case = preview_case
    case.transfer["status"] = status
    case.transfer["categories"] = ["identity_public"]
    result = case.preview()
    assert result["categories"] == ["identity_public"]
    assert "care_summary" not in result and "ownership_record" not in result
    assert case.summary_calls == 0 and case.auth_calls == 1


@pytest.mark.parametrize("change", [
    ("transfer", "status", "accepted"),
    ("transfer", "status", "canceled"),
    ("transfer", "horse_id", "missing"),
    ("transfer", "destination_barn_id", "changed-destination"),
    ("transfer", "to_owner_user_id", "changed-recipient"),
    ("transfer", "categories", ["identity_public"]),
    ("horse", "primary_owner_id", "new-owner"),
    ("horse", "barn_id", "destination"),
    ("horse", "secondary_owner_ids", []),
    ("horse", "removed_custodian_user_ids", ["owner"]),
    ("horse", "name", "New current name"),
    ("actor", "role", "staff"),
    ("actor", "barn_id", "destination"),
    ("actor", "home_barn_id", "changed-home"),
    ("actor", "active_membership_id", "changed-membership"),
    ("actor", "session_version", 1),
    ("actor", "account_status", "suspended"),
    ("actor", "role_status", "pending_review"),
    ("actor", "email_verified", False),
])
def test_preview_current_authority_change_during_projection_discards_snapshot(preview_case, change):
    from fastapi import HTTPException
    case = preview_case
    target, key, value = change
    case.after_summary = lambda: getattr(case, target).__setitem__(key, value)
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404
    assert case.summary_calls == case.auth_calls == 1


@pytest.mark.parametrize("stands_as", ["record_person", "guardian"])
def test_preview_current_authority_who_stops_standing_during_projection_gets_nothing(preview_case, monkeypatch, stands_as):
    """Their link or their place on the owner record ends; the horse, the transfer and their session don't change."""
    from fastapi import HTTPException
    from core import care_item_instructions as cii
    case = preview_case
    guards = {"now": stands_as == "guardian"}

    async def guardian_of_minor_owner(*_args, **_kwargs):
        return guards["now"]
    monkeypatch.setattr(cii, "guardian_of_minor_owner", guardian_of_minor_owner)
    case.actor = {"id": "person", "role": "horse_owner", "barn_id": "source"}
    case.db.rows["users"] = [{"id": "person"}]
    case.db.rows["owners"] = [{"id": "owner-record", "user_id": "person" if stands_as == "record_person" else "someone-else"}]
    case.horse["secondary_owner_ids"] = ["co-owner", "owner-record"]
    assert case.preview()["horse_id"] == "preview-horse"   # as they stood, they may read it

    def stop():
        guards["now"] = False
        case.db.rows["owners"][0]["user_id"] = "someone-else"
    case.after_summary = stop
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404


@pytest.mark.parametrize("status", [401, 403])
def test_preview_current_authority_reauthentication_refusal_discards_snapshot(preview_case, status):
    from fastapi import HTTPException
    case = preview_case
    case.after_summary = lambda: setattr(case, "refresh_error", HTTPException(status, "Synthetic authentication refusal"))
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == status
    assert case.summary_calls == case.auth_calls == 1


@pytest.mark.parametrize("collection", [
    "horse_transfer_requests", "horses", "horse_care_profiles", "horse_owner_visibility_policy",
])
def test_preview_current_authority_unavailable_source_has_no_fallback_or_effect(preview_case, collection):
    case = preview_case
    case.db.failed_collection = collection
    with pytest.raises(RuntimeError, match="Synthetic source unavailable"):
        case.preview()
    case.db.failed_collection = None
    assert case.preview()["identity_public"]["id"] == "preview-horse"


@pytest.mark.parametrize("collection", ["horse_transfer_requests", "horses"])
def test_preview_current_authority_recheck_unavailable_discards_snapshot(preview_case, collection):
    case = preview_case
    case.after_summary = lambda: setattr(case.db, "failed_collection", collection)
    with pytest.raises(RuntimeError, match="Synthetic source unavailable"):
        case.preview()
    assert case.summary_calls == case.auth_calls == 1


def test_preview_current_authority_legacy_owner_and_removed_manager(preview_case):
    from fastapi import HTTPException
    case = preview_case
    case.horse.pop("primary_owner_id")
    assert case.preview()["identity_public"]["id"] == "preview-horse"
    case.actor = {"id": "removed-manager", "role": "barn_manager", "barn_id": "source"}
    case.horse["removed_custodian_user_ids"] = ["removed-manager"]
    with pytest.raises(HTTPException) as error:
        case.preview()
    assert error.value.status_code == 404
    assert case.summary_calls == case.auth_calls == 1
