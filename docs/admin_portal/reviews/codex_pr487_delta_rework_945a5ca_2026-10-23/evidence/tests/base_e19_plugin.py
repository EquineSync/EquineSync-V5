"""Isolated review runner: reuse classification, never start global app lifespan."""
import importlib.util
import os
import socket
from pathlib import Path
import pytest

ROOT = Path('/private/tmp/equinesync-pr487-945a5ca/base-e19b538')
os.environ.update({
 'APP_ENV': 'test', 'JWT_SECRET': 'equinesync-review-pr487-synthetic-jwt-secret-2026',
 'MONGO_URL': 'mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=10',
 'DB_NAME': 'equinesync_pr487_network_blocked', 'SCHEDULER_ENABLED':'false',
 'DISABLE_DUNNING_TICK':'true', 'RATE_LIMIT_ENABLED':'false',
 'STRIPE_API_KEY':'sk_test_review_placeholder', 'STRIPE_WEBHOOK_SECRET':'whsec_review_placeholder',
 'RESEND_API_KEY':'re_review_placeholder', 'PYTHONDONTWRITEBYTECODE':'1',
})
os.environ.pop('INPUT_RECOVERY_TEST_MONGO_URL', None)
os.environ.pop('CI', None)
os.environ.pop('GITHUB_ACTIONS', None)
spec = importlib.util.spec_from_file_location('source_conftest_environment', ROOT/'backend/tests/conftest.py')
original = importlib.util.module_from_spec(spec)
spec.loader.exec_module(original)
pytest_collection_modifyitems = original.pytest_collection_modifyitems

def no_connect(self, address):
    raise OSError('Review runner forbids all socket connects')
socket.socket.connect = no_connect
socket.socket.connect_ex = no_connect

@pytest.fixture(scope='session')
def _require_mongo():
    pytest.skip('Review limit: real Mongo tests not run; all network connects blocked')
