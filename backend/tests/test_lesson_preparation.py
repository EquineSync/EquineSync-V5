"""Offline route/projection tests; existing relationship policy is a read seam."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import httpx
from fastapi import FastAPI, HTTPException
import pytest

from core import lesson_preparation as lp
from routes.own_lessons import build_router


USER = {'id': 'participant', 'barn_id': 'a', 'role': 'rider'}
LESSON = {'id': 'lesson', 'barn_id': 'a', 'rider_id': 'rider',
          'start_time': '2026-11-02T17:00:00-06:00', 'duration_min': 45,
          'trainer_name': 'Taylor', 'horse_name': 'Cedar', 'location_name': 'Arena',
          'updated_at': '2026-10-17T15:00:00Z', 'notes': 'PRIVATE-TRAINER',
          'completion_notes': 'PRIVATE-COMPLETION', 'price_cents': 5000,
          'invoice_id': 'PRIVATE-INVOICE', 'provider_id': 'PRIVATE-PROVIDER'}


@pytest.fixture(autouse=True)
def _no_arena_bookings(monkeypatch):
    """The fake database holds only lessons; arena bookings are read only with FACILITY_FEATURES=arena_requests."""
    monkeypatch.delenv('FACILITY_FEATURES', raising=False)


class Lessons:
    def __init__(self, row):
        self.row = deepcopy(row); self.calls = []; self.on_read = None

    async def find_one(self, query, projection):
        self.calls.append((query, projection))
        if self.on_read: self.on_read(len(self.calls), self.row)
        if not self.row or self.row['id'] != query['id'] or self.row['barn_id'] != query['barn_id'] or self.row['rider_id'] not in query['rider_id']['$in']:
            return None
        return {key: deepcopy(value) for key, value in self.row.items() if projection.get(key) == 1}


class Database:
    def __init__(self, row): self.lessons = Lessons(row)
    def __getattr__(self, key): raise AssertionError('No other collection may be read: ' + key)


def run(monkeypatch, *, user=None, row=None, allowed=None, path='/api/my-lessons/lesson/preparation', on_read=None):
    db = Database(LESSON if row is None else row)
    db.lessons.on_read = on_read
    calls = []
    async def visible(database, actor):
        assert database is db
        calls.append(deepcopy(actor))
        if actor['role'] not in {'rider', 'parent', 'horse_owner'}:
            raise HTTPException(403, 'Unavailable')
        return deepcopy(allowed(len(calls)) if allowed else [{'id': 'rider', 'full_name': 'Riley'}])
    monkeypatch.setattr(lp, 'visible_riders', visible)
    async def actor(): return deepcopy(user or USER)
    app = FastAPI(); app.include_router(build_router(db=db, get_current_user=actor), prefix='/api')
    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            return await client.get(path)
    return asyncio.run(request()), db, calls


@pytest.mark.parametrize('role', ['rider', 'parent', 'horse_owner'])
def test_only_recorded_selected_lesson_no_private_or_financial_reads(monkeypatch, role):
    result, db, calls = run(monkeypatch, user={**USER, 'role': role})
    assert result.status_code == 200
    body = result.json()['preparation']
    assert body['available'] and body['read_only']
    assert body['method'] == 'recorded_lesson_checklist'
    assert body['source']['recorded_as_of'] == LESSON['updated_at']
    assert body['facts']['horse_name'] == 'Cedar' and body['questions'] == []
    assert 'not an AI assessment' in body['message']
    assert not any(value in result.text for value in ['PRIVATE-', 'price_cents', 'invoice_id', 'provider_id'])
    assert len(db.lessons.calls) == 2 and len(calls) == 2
    assert result.headers['cache-control'] == 'private, no-store'


@pytest.mark.parametrize('role', ['trainer', 'barn_manager', 'admin'])
def test_family_only_policy_denies_staff_before_lesson_read(monkeypatch, role):
    result, db, _ = run(monkeypatch, user={**USER, 'role': role})
    assert result.status_code == 403 and not db.lessons.calls


@pytest.mark.parametrize('change', [{'barn_id': 'b'}, {'rider_id': 'other'}, {'id': 'other'}, {'deleted_at': '2026-10-17'}])
def test_unrelated_or_unavailable_lesson_is_generic_404(monkeypatch, change):
    result, _, _ = run(monkeypatch, row={**LESSON, **change})
    assert result.status_code == 404 and 'Cedar' not in result.text
    assert result.headers['cache-control'] == 'private, no-store'


def test_relationship_revoked_during_source_read_hides_response(monkeypatch):
    result, _, _ = run(monkeypatch, allowed=lambda count: [{'id': 'rider'}] if count == 1 else [])
    assert result.status_code == 404 and 'Cedar' not in result.text


def test_lesson_changed_during_source_read_requires_refresh(monkeypatch):
    def change(count, row):
        if count == 2: row['horse_name'] = 'Oak'
    result, _, _ = run(monkeypatch, on_read=change)
    assert result.status_code == 409 and 'Cedar' not in result.text and 'Oak' not in result.text


def test_missing_and_invalid_fields_are_questions_not_inferred_facts(monkeypatch):
    row = {**LESSON, 'horse_name': '', 'trainer_name': None, 'location_name': ' ',
           'duration_min': True, 'start_time': '2026-11-02', 'updated_at': None}
    result, _, _ = run(monkeypatch, row=row)
    body = result.json()['preparation']
    assert len(body['questions']) == 5 and body['source']['recorded_as_of'] is None
    assert body['facts']['horse_name'] is None and body['facts']['start_time'] is None
    assert 'no horse is chosen' in next(q['text'] for q in body['questions'] if q['field'] == 'horse_name')


@pytest.mark.parametrize('change', [{'cancelled': True}, {'status': 'cancelled'}, {'completed': True}, {'status': 'completed'}])
def test_cancelled_or_completed_is_not_an_upcoming_preparation(monkeypatch, change):
    result, _, _ = run(monkeypatch, row={**LESSON, **change})
    body = result.json()['preparation']
    assert not body['available'] and body['checklist'] == [] and body['questions'] == []


def test_lane_has_no_extra_data_prompt_or_financial_expansion(monkeypatch):
    result, db, calls = run(monkeypatch, path='/api/my-lessons/lesson/preparation?include=invoices')
    assert result.status_code == 422 and not db.lessons.calls and not calls


def test_projection_allowlist_does_not_rely_on_database_stripping(monkeypatch):
    original = Lessons.find_one
    async def broad(self, query, projection):
        value = await original(self, query, projection)
        return {**value, 'invoice_id': 'PRIVATE-INVOICE', 'notes': 'PRIVATE-NOTES'} if value else value
    monkeypatch.setattr(Lessons, 'find_one', broad)
    result, _, _ = run(monkeypatch)
    assert result.status_code == 200 and 'PRIVATE-' not in result.text
