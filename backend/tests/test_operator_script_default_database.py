"""Operator scripts fall back to DB_NAME when the connection string names no database.

PyMongo raises ConfigurationError from get_default_database() when the URI has
no database, so `default=None` crashed both scripts against staging's URI.
"""
import importlib
import sys
from pathlib import Path

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@pytest.mark.parametrize("module", ["scripts.mark_email_verified", "scripts.reconcile_grant_access"])
def test_no_database_in_the_uri_is_none_not_a_crash(module):
    script = importlib.import_module(module)
    # Parsing only: no server is contacted.
    assert script._default_database(AsyncIOMotorClient("mongodb://127.0.0.1:1/", connect=False)) is None
    named = script._default_database(AsyncIOMotorClient("mongodb://127.0.0.1:1/staging_db", connect=False))
    assert named is not None and named.name == "staging_db"
