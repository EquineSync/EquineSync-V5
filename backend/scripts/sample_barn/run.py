"""One seed run, start to finish.

``seed`` is handed everything it needs (the app client, the database, the
environment, the cast and the anchor) and reads nothing else. The script
(``scripts/seed_sample_barn.py``) and the tests call it the same way.

Order, and why:

1. Both locks. Before anything else, every time, even though the script has
   already checked them: this function is the only way rows get written.
2. The passwords of the people who sign in. A missing one stops the run here,
   before any write.
3. The old sample barn is removed. A re-run builds the barn again around
   today's anchor, so everything moves to the new day.
4. Each pack whose switches are on is built, through the app's own routes,
   with tagging on and nothing able to leave the process.
5. The notices the build queued are settled inside the app, so a running
   server finds none waiting to be sent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping

from scripts.sample_barn import VERSION, locks, packs, sends, settings, tags, teardown
from scripts.sample_barn.cast import Cast
from scripts.sample_barn.clock import Anchor
from scripts.sample_barn.driver import Driver


@dataclass
class Run:
    """What a pack is handed."""
    driver: Driver
    cast: Cast
    anchor: Anchor
    env: Mapping[str, str]
    database: Any                                   # the plain (blocking) database, for reading back only
    made: Dict[str, Any] = field(default_factory=dict)      # what earlier packs left for later ones (ids by key)
    notes: List[str] = field(default_factory=list)          # things the report should say

    def password(self, person_key: str) -> str:
        return settings.password_for(person_key, self.env)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


@dataclass
class Report:
    """What a run did. Holds counts and names of settings and packs, never a
    person, a password or a connection."""
    version: str
    anchor: str
    removed_first: Dict[str, int] = field(default_factory=dict)
    built: List[str] = field(default_factory=list)
    off: Dict[str, List[str]] = field(default_factory=dict)       # pack -> the switches that are off
    rows_off: List[int] = field(default_factory=list)              # screen rows left as gaps by a switch
    rows: Dict[str, int] = field(default_factory=dict)             # tagged rows now in the database, by collection
    foreign: Dict[str, int] = field(default_factory=dict)          # writes that reached a row the seed did not make
    held: Dict[str, Any] = field(default_factory=dict)             # what was stopped from being sent
    notices_settled: int = 0
    notes: List[str] = field(default_factory=list)

    def lines(self) -> List[str]:
        out = [f"Sample barn {self.version}, anchored on {self.anchor}."]
        if self.removed_first:
            out.append(f"Removed the previous sample barn first: {sum(self.removed_first.values())} rows.")
        out.append("Packs built: " + (", ".join(self.built) or "none") + ".")
        for name, switches in sorted(self.off.items()):
            out.append(f"Pack not built (gap): {name}: {', '.join(switches)} is off in this environment.")
        if self.rows_off:
            out.append("Screen rows left as gaps by a switch: " + ", ".join(str(row) for row in sorted(self.rows_off)) + ".")
        out.append(f"Tagged rows: {sum(self.rows.values())} in {len(self.rows)} collections.")
        for name, count in sorted(self.rows.items()):
            out.append(f"  {name}: {count}")
        if self.foreign:
            out.append("Rows the seed did not make were written to (the teardown cannot undo these): "
                       + ", ".join(f"{name} x{count}" for name, count in sorted(self.foreign.items())) + ".")
        mail = self.held.get("mail_not_sent") or {}
        out.append(f"Sent: nothing. Mail the app would have sent and did not: {sum(mail.values())}. "
                   f"Outbound requests refused: {len(self.held.get('refused') or [])}.")
        out.append(f"Notices settled inside the app: {self.notices_settled}.")
        out.extend(self.notes)
        return out


def _settle_notices(driver: Driver, database) -> int:
    """Deliver, inside the app only, every notice the seed's own rows queued.

    A task the seed creates queues a notice for the app's dispatcher. Left
    queued, a running server would pick it up and could mail it. Dispatching
    it here with no mailer delivers the in-app notice and marks it done, which
    is what the dispatcher itself does where mail is not configured.
    """
    import notifications
    from core.db import db

    waiting = [row["id"] for row in database.task_events.find(
        {**tags.TAG_FILTER, "dispatched_at": {"$exists": False}}, {"_id": 0, "id": 1}) if row.get("id")]

    async def settle() -> int:
        done = 0
        for event_id in waiting:
            if await notifications.dispatch_now(db, event_id, None):
                done += 1
        return done

    return driver.client.portal.call(settle) if waiting else 0


def seed(client, database, env: Mapping[str, str], cast: Cast, anchor: Anchor) -> Report:
    """Build the sample barn in ``database`` through ``client`` (the app).

    ``database`` is the plain (blocking) handle on the same database the app
    writes to. Raises ``locks.Refused``, ``settings.MissingSetting`` or
    ``driver.StepFailed``; nothing is written before the first two can.
    """
    locks.require_unlocked(env)
    locks.require_same_database(env, database.name)
    settings.require_passwords([person.key for person in cast.sign_ins()], env)

    report = Report(version=VERSION, anchor=anchor.today.isoformat())
    with sends.nothing_leaves() as held, tags.tagging(database.name) as tally:
        report.removed_first = teardown.teardown(database)["rows"]
        run = Run(driver=Driver(client), cast=cast, anchor=anchor, env=env, database=database)
        for pack in packs.PACKS:
            off = packs.switches_off(pack, env)
            if off:
                report.off[pack.NAME] = [str(switch) for switch in off]
                report.rows_off.extend(row for row in pack.ROWS if row not in report.rows_off)
                continue
            pack.build(run)
            report.built.append(pack.NAME)
        report.notices_settled = _settle_notices(run.driver, database)
        report.foreign = dict(tally.foreign)
        report.held = held.summary()
        report.notes = list(run.notes)
    report.rows_off = [row for row in report.rows_off
                       if not any(row in pack.ROWS for pack in packs.PACKS if pack.NAME in report.built)]
    report.rows = teardown.count_tagged(database)
    return report


def remove(database, env: Mapping[str, str], *, delete_file=None, dry_run: bool = False) -> Dict[str, Any]:
    """Remove the sample barn from ``database``: every tagged row and the
    files those rows name. Both locks first, as for a seed."""
    locks.require_unlocked(env)
    locks.require_same_database(env, database.name)
    return teardown.teardown(database, delete_file=delete_file, dry_run=dry_run)
