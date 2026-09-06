"""SCRATCH / THROWAWAY diagnostic script -- not meant to be merged.

Answers three questions about the REAL GitHub Actions runner, against the
REAL mongo:7 service ci.yml already provisions, in one run:

1. What CI/GITHUB_* env vars does this runner actually set? (the
   `_in_ci()` fail-loud/skip split in conftest.py keys off this)
2. Per-block wall-clock timing of core.lifespan.on_startup() against a
   REACHABLE Mongo -- not just "does the health-check ping succeed", but
   what the ~40 create_index/update_one/find_one calls across on_startup
   actually cost against a real, freshly-started mongo:7 container.
3. The value of runtime_state.snapshot()["indexes_ensured"] after startup
   -- and, since that flag is known to latch True *before* several later
   index-creation blocks even run (see PR #30 discussion), whether the
   specific index test_subscriptions_15g.py depends on
   (subscriptions.stripe_subscription_id, unique+sparse) actually exists,
   checked directly via index_information() rather than trusting the flag.
"""
import logging
import os
import sys
import time

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/tests")

print("=" * 70)
print("1. CI / GITHUB_* environment variables actually set on this runner")
print("=" * 70)
for k, v in sorted(os.environ.items()):
    if k == "CI" or k.startswith("GITHUB_"):
        print(f"  {k}={v}")

events = []
t0 = time.monotonic()


class TimingHandler(logging.Handler):
    def emit(self, record):
        events.append((time.monotonic() - t0, record.name, record.getMessage()[:120]))


handler = TimingHandler()
logging.getLogger("core.lifespan").addHandler(handler)
logging.getLogger("core.lifespan").setLevel(logging.INFO)
logging.getLogger().addHandler(handler)
logging.getLogger().setLevel(logging.INFO)

from fastapi.testclient import TestClient  # noqa: E402
from server import app  # noqa: E402
from core import runtime_state  # noqa: E402

print()
print("=" * 70)
print("2. core.lifespan.on_startup() per-block wall-clock timing (real Mongo)")
print("=" * 70)
print(f"[{time.monotonic()-t0:.3f}s] import complete, entering TestClient context...")
with TestClient(app) as test_client:
    startup_elapsed = time.monotonic() - t0
    print(f"[{startup_elapsed:.3f}s] TestClient __enter__ returned (on_startup finished)")

    print()
    for elapsed, name, msg in events:
        print(f"  t={elapsed:7.3f}s  [{name}]  {msg}")

    print()
    print("=" * 70)
    print("3. runtime_state and the specific index test_subscriptions_15g.py needs")
    print("=" * 70)
    snap = runtime_state.snapshot()
    print(f"  runtime_state.snapshot()['indexes_ensured'] = {snap['indexes_ensured']}")
    print(f"  full snapshot: {snap}")

    from pymongo import MongoClient
    mongo_url = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
    db_name = os.environ.get("DB_NAME", "equinesync_ci")
    probe = MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
    db = probe[db_name]
    existing = db.subscriptions.index_information()
    found = any(
        info.get("key") == [("stripe_subscription_id", 1)] and info.get("unique", False)
        for info in existing.values()
    )
    print(f"  subscriptions.stripe_subscription_id unique+sparse index exists: {found}")
    print(f"  full subscriptions index_information(): {existing}")
    probe.close()

print()
print(f"TOTAL on_startup wall-clock time in this run: {startup_elapsed:.3f}s")
