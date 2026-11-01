"""The digest log records every send, under the real unique indexes.

- A second daily send the same day (send-me after the daily pass) updates the
  day's row instead of failing after the email went, and moves its window on,
  so the next digest does not repeat what it carried.
- A weekly recap row has its own for_date key: the daily index is unique on
  (owner, for_date) and not partial, so weekly rows without one counted as
  null and every week after an owner's first failed to record.
- The daily window reads daily rows only.

Real Mongo, private database.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio

import owner_digest as D


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_dlog_{uuid.uuid4().hex[:8]}"]
        try:
            await D.ensure_digest_indexes(db)
            await db.users.insert_one({"id": "own1", "barn_id": "barn-a", "email": "own1@example.com",
                                       "full_name": "Own", "role": "horse_owner", "minor_status": "adult"})
            mails = []

            async def send(**kw):
                mails.append(kw)
                return {"id": f"m{len(mails)}"}
            await callback(db, {"send": send}, mails)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def _daily(generated_at):
    return {"owner_user_id": "own1", "generated_at": generated_at, "for_date": generated_at[:10], "horse_count": 1,
            "sections": [{"horse_name": "Halo", "lines": ["Halo was fed."]}], "updates_count": 1}


def test_a_second_send_the_same_day_updates_its_row_and_moves_the_window(monkeypatch):
    async def check(db, mailer, mails):
        morning = datetime.now(timezone.utc).replace(hour=7, minute=0, second=0, microsecond=0)
        payloads = iter([_daily(morning.isoformat()), _daily((morning + timedelta(hours=5)).isoformat())])

        async def build(_db, _uid, now=None):
            return next(payloads)
        monkeypatch.setattr(D, "build_digest_for_owner", build)
        first = await D.send_digest_to_owner(db, mailer, "own1")
        second = await D.send_digest_to_owner(db, mailer, "own1")     # send-me after the daily pass
        assert first["sent"] is True and second["sent"] is True and len(mails) == 2
        rows = await db.notification_digest_log.find({"owner_user_id": "own1"}, {"_id": 0}).to_list(10)
        assert len(rows) == 1 and rows[0]["window_until"] == (morning + timedelta(hours=5)).isoformat()
        assert await D.already_sent_today(db, "own1", morning.date().isoformat())
    _scenario(check)


def test_weekly_recaps_record_every_week_beside_the_daily_rows(monkeypatch):
    async def check(db, mailer, mails):
        weeks = iter(["2026-W44", "2026-W45"])

        async def build(_db, _uid, now=None):
            return {"owner_user_id": "own1", "for_week": next(weeks), "horse_count": 1,
                    "sections": [{"horse_name": "Halo", "lines": ["A calm week."]}], "updates_count": 1}
        monkeypatch.setattr(D, "build_weekly_recap_for_owner", build)
        await db.notification_digest_log.insert_one({"id": "d1", "owner_user_id": "own1", "for_date": "2026-11-01",
                                                     "sent_at": "2026-11-01T07:00:00+00:00"})
        assert (await D.send_weekly_recap_to_owner(db, mailer, "own1"))["sent"] is True
        assert (await D.send_weekly_recap_to_owner(db, mailer, "own1"))["sent"] is True
        assert await D.already_sent_this_week(db, "own1", "2026-W44")
        assert await D.already_sent_this_week(db, "own1", "2026-W45")
        assert await db.notification_digest_log.count_documents({"owner_user_id": "own1", "kind": "weekly"}) == 2
    _scenario(check)


def test_the_daily_window_reads_daily_rows_only(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger,owner_update_email")

    async def check(db, mailer, mails):
        now = datetime.now(timezone.utc)
        daily_end = (now - timedelta(hours=10)).isoformat()
        await db.notification_digest_log.insert_many([
            {"id": "d1", "owner_user_id": "own1", "for_date": daily_end[:10], "sent_at": daily_end, "window_until": daily_end},
            {"id": "w1", "owner_user_id": "own1", "for_date": "week:2026-W44", "for_week": "2026-W44", "kind": "weekly",
             "sent_at": (now - timedelta(hours=1)).isoformat()}])
        seen = {}

        async def digest_updates(_db, _uid, _prefs, since, until):
            seen["since"] = since
            return []
        from core import owner_update_email as oue
        monkeypatch.setattr(oue, "digest_updates", digest_updates)
        await D._owner_updates_for(db, "own1", now)
        assert seen["since"] == daily_end
    _scenario(check)


def test_a_weekly_pass_then_a_restart_in_the_same_hour_sends_once(monkeypatch):
    """Production runs the weekly pass in the Sunday 18:00 UTC hour; a process
    restarted in that hour runs it again 45 s after boot. The week's row now
    records reliably, so the second pass finds it and sends nothing."""
    async def check(db, mailer, mails):
        sunday = datetime(2026, 11, 8, 18, 5, tzinfo=timezone.utc)

        async def build(_db, _uid, now=None):
            return {"owner_user_id": "own1", "for_week": D._iso_week_key(now), "horse_count": 1,
                    "sections": [{"horse_name": "Halo", "lines": ["A calm week."]}], "updates_count": 1}
        monkeypatch.setattr(D, "build_weekly_recap_for_owner", build)
        await db.notification_digest_log.insert_one({"id": "w0", "owner_user_id": "own1", "for_week": "2026-W44",
                                                     "kind": "weekly", "sent_at": "2026-11-01T18:05:00+00:00"})
        first = await D.run_weekly_recap_pass(db, mailer, now=sunday)
        again = await D.run_weekly_recap_pass(db, mailer, now=sunday + timedelta(minutes=10))   # after a restart
        assert first["sent"] == 1 and again["sent"] == 0 and len(mails) == 1
    _scenario(check)


def test_a_daily_pass_run_twice_the_same_day_sends_once(monkeypatch):
    async def check(db, mailer, mails):
        async def build(_db, _uid, now=None):
            return _daily(datetime.now(timezone.utc).isoformat())
        monkeypatch.setattr(D, "build_digest_for_owner", build)
        first = await D.run_daily_digest_pass(db, mailer)
        again = await D.run_daily_digest_pass(db, mailer)
        assert first["sent"] == 1 and again["sent"] == 0 and len(mails) == 1
    _scenario(check)
