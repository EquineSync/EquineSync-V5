"""FF-40-R005: no public developer API is offered. The generated schema is
the app's internal surface; API_SCHEMA_PUBLIC=false removes it per
environment. Runs the real app factory in a subprocess so the module-level
switch is read fresh."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent

PROBE = """
import server
paths = {r.path for r in server.app.routes}
print(server.app.openapi_url, '/docs' in paths, '/redoc' in paths)
"""


def _probe(value=None):
    env = {k: v for k, v in os.environ.items() if k != "API_SCHEMA_PUBLIC"}
    env.setdefault("MONGO_URL", "mongodb://127.0.0.1:1"); env.setdefault("DB_NAME", "equinesync_schema_probe")
    env.setdefault("JWT_SECRET", "probe")
    if value is not None:
        env["API_SCHEMA_PUBLIC"] = value
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.strip().splitlines()[-1]


def test_schema_and_docs_stay_published_by_default():
    local_env = BACKEND / ".env"
    if local_env.exists() and "API_SCHEMA_PUBLIC" in local_env.read_text():
        import pytest
        pytest.skip("backend/.env sets API_SCHEMA_PUBLIC; the default cannot be observed here")
    assert _probe() == "/openapi.json True True"


def test_api_schema_public_false_removes_schema_and_docs():
    assert _probe("false") == "None False False"
    assert _probe(" OFF ") == "None False False"


def test_the_status_record_says_no_developer_api_is_offered():
    text = (ROOT / "docs" / "DEVELOPER_API_STATUS.md").read_text()
    assert "No public developer API is offered" in text
    assert "API_SCHEMA_PUBLIC" in text
