"""Authenticated identity responses cannot be reused as a previous account."""
import asyncio
import copy
import os

os.environ.setdefault('MONGO_URL', 'mongodb://127.0.0.1:28086')
os.environ.setdefault('DB_NAME', 'es_test_auth_cache_no_connection')
os.environ.setdefault('JWT_SECRET', 'local-auth-cache-test-secret-not-for-deployment')
os.environ.setdefault('APP_ENV', 'test')

import httpx
from fastapi import FastAPI
from routes.auth import build_router, create_token


class Cursor:
    async def to_list(self, *args, **kwargs):
        return []


class Collection:
    def __init__(self, records=()):
        self.records = records

    async def find_one(self, query, projection=None):
        return next((copy.deepcopy(row) for row in self.records if all(row.get(k) == v for k, v in query.items())), None)

    def find(self, *args, **kwargs):
        return Cursor()

    async def count_documents(self, *args, **kwargs):
        return 0


class DB:
    def __init__(self):
        self.users = Collection([
            {'id': 'guardian', 'full_name': 'Sam', 'role': 'parent', 'barn_id': 'barn-a', 'email_verified': True},
            {'id': 'owner', 'full_name': 'Alex', 'role': 'horse_owner', 'barn_id': 'barn-a', 'email_verified': True},
        ])
        self.barns = Collection([{'id': 'barn-a', 'name': 'Barn A', 'status': 'active'}])

    def __getattr__(self, name):
        return Collection()

    def __getitem__(self, name):
        return getattr(self, name)


def test_auth_me_is_private_no_store_and_resolves_each_bearer_without_cache_reuse():
    async def scenario():
        app = FastAPI()
        app.include_router(build_router(DB()), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            for user_id, role in [('guardian', 'parent'), ('owner', 'horse_owner')]:
                response = await client.get('/api/auth/me', headers={'Authorization': 'Bearer ' + create_token(user_id, role, 'barn-a')})
                assert response.status_code == 200, response.text
                assert response.json()['id'] == user_id
                assert response.json()['barn_id'] == 'barn-a'
                assert response.headers['cache-control'] == 'no-store, private'
                assert response.headers['pragma'] == 'no-cache'
                assert set(response.headers['vary'].split(', ')) == {'Authorization', 'X-Active-Barn'}
            denied = await client.get('/api/auth/me')
            assert denied.status_code == 401
            assert 'full_name' not in denied.json()
    asyncio.run(scenario())
