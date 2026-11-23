"""The credential queue's database order on its own (founder Q24-2; #1530): for the shapes every writer stores
(pc.iso), the database reads each waiting time as pc.waiting_instant does, so its first page already agrees with Python
and nothing is left for Python to read.

The route cross-checks the database against Python and pages on until they agree, which keeps the final list right
even if the aggregation misreads a value; these tests pin that the aggregation is right by itself, by watching the
reads it makes. Kept apart from test_provider_credential_queue_clock.py so that file's mutation catches carry over.

Real application and test DB; the privileged session is stubbed as in test_provider_credentials.py."""
from datetime import datetime, timedelta, timezone

import pytest

import test_provider_credentials as tpc


@pytest.fixture
def step_ups(monkeypatch):
    monkeypatch.setattr(tpc.privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})


def _spy_queue_reads(monkeypatch):
    """Records each read the queue makes of provider credentials: ("page", rows) for the database-ordered pages,
    ("others", rows) for the claims left to Python, ("ties", rows) for the millisecond tie group."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.aggregate
    reads = []

    def spy(self, pipeline, *a, **k):
        cursor = real(self, pipeline, *a, **k)
        if self.name != "provider_credentials":
            return cursor
        kind = ("page" if any("$skip" in stage for stage in pipeline)
                else "others" if {"$match": {"_waiting_ms": None}} in pipeline else "ties")
        to_list = cursor.to_list

        async def counted(*la, **lk):
            rows = await to_list(*la, **lk)
            reads.append((kind, len(rows)))
            return rows
        cursor.to_list = counted
        return cursor
    monkeypatch.setattr(AsyncIOMotorCollection, "aggregate", spy)
    return reads


def _queue_with(client, db, monkeypatch, rows):
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.insert_many([{**base, "license_key": f"{r['id']}", **r} for r in rows])
    reads = _spy_queue_reads(monkeypatch)
    got = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H())
    assert got.status_code == 200, got.text
    return reads, got.json()["items"]


def test_the_database_orders_dates_alone_itself_in_one_page(client, isolated_app_database, monkeypatch, step_ups):
    """600 claims waiting since a date alone, each a different day: the database reads each as the end of its day, as
    Python does, so they all agree and one page of 500 is enough. Read otherwise, none would agree and the queue would
    page on through every one."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    today = datetime.now(timezone.utc).date()
    reads, items = _queue_with(client, db, monkeypatch, [
        {"id": f"day-{n}", "waiting_since": (today - timedelta(days=n + 1)).isoformat()} for n in range(600)])
    assert [k for k, _ in reads].count("page") == 1
    assert [r for r in reads if r[0] == "others"] == [("others", 0)]
    assert len(items) == 500 and items[0]["id"] == "day-599"


def test_the_database_falls_back_to_created_at_itself(client, isolated_app_database, monkeypatch, step_ups):
    """600 claims with an empty, null, zero or false waiting_since and their own created_at: the database falls back to
    created_at as Python does, so it orders them all itself and nothing is left for Python to read."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    empties = ["", None, 0, False]
    reads, items = _queue_with(client, db, monkeypatch, [
        {"id": f"empty-{n}", "waiting_since": empties[n % 4],
         "created_at": (now - timedelta(minutes=n + 1)).isoformat()} for n in range(600)])
    assert [r for r in reads if r[0] == "others"] == [("others", 0)]
    assert [k for k, _ in reads].count("page") == 1
    assert len(items) == 500 and items[0]["id"] == "empty-599"


def test_year_0_is_left_to_python_and_never_paged_through(client, isolated_app_database, monkeypatch, step_ups):
    """600 claims stored as year 0 (which Python can't read) and one real wait: the database's date pattern leaves year 0
    out, so the real wait is the only claim it orders, one short page, and the 600 go straight to Python, last."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    reads, items = _queue_with(client, db, monkeypatch, [
        {"id": f"zero-{n}", "waiting_since": "0000-01-01"} for n in range(600)])
    assert reads[0] == ("page", 1)
    assert [k for k, _ in reads].count("page") == 1
    assert [r for r in reads if r[0] == "others"] == [("others", 600)]
    assert len(items) == 500 and items[0]["id"] not in {f"zero-{n}" for n in range(600)}


def test_representative_waits_agree_with_python_on_the_first_page(client, isolated_app_database, monkeypatch,
                                                                    step_ups):
    """600 waiting claims an hour or so apart from 2 to 30 Nov 2026 (weekends included), in every shape a writer stores
    or a hand might: pc.iso with and without a fraction, a Z with milliseconds, another offset, a date alone (on three
    dates, so many tie), a stored date, and created_at alone. The database reads every one as Python does, so a single
    page agrees, nothing is left for Python, and the list is Python's own order of the longest 500 waits."""
    from core import provider_credentials as pc
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    start = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
    eastern = timezone(timedelta(hours=-5))
    rows = []
    for n in range(600):
        at = start + timedelta(hours=n, minutes=7 * n, seconds=n % 60, microseconds=(n * 1237) % 1_000_000)
        shape = n % 7
        if shape == 0:
            ws = at.isoformat()                                                   # pc.iso, microseconds
        elif shape == 1:
            ws = at.replace(microsecond=0).isoformat()                            # pc.iso, whole seconds
        elif shape == 2:
            ws = at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"                  # a Z, milliseconds
        elif shape == 3:
            ws = at.astimezone(eastern).isoformat()                               # another offset
        elif shape == 4:
            ws = (start.date() + timedelta(days=n % 21)).isoformat()              # a date alone
        elif shape == 5:
            ws = at.replace(tzinfo=None, microsecond=at.microsecond // 1000 * 1000)  # a stored date (ms)
        else:
            ws = None                                                             # created_at alone
        rows.append({"id": f"rep-{n:03d}", "waiting_since": ws, "created_at": at.isoformat()})
    reads, items = _queue_with(client, db, monkeypatch, rows)
    assert [k for k, _ in reads].count("page") == 1
    assert [r for r in reads if r[0] == "others"] == [("others", 0)]
    stored = list(db.provider_credentials.find({"status": pc.PENDING_REVIEW}, {"_id": 0}))
    expected = [r["id"] for r in sorted(stored, key=lambda r: (pc.waiting_instant(r), r["created_at"]))][:500]
    assert [r["id"] for r in items] == expected
