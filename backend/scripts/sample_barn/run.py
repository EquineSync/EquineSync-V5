"""One seed run, start to finish.

``seed`` is handed everything it needs (the app client, the database, the
environment, the cast and the anchor) and reads nothing else. The script
(``scripts/seed_sample_barn.py``) and the tests call it the same way.

Order, and why:

1. Every lock (``require_locks``). The environment's two, again, even though
   the script has already checked them, and then both asked of the server
   that was actually reached. The functions here are the only way rows get
   written.
2. The passwords of the people who sign in, then the cast's parts (each part
   the packs read is named, or null to leave it out on purpose) and its
   addresses (each in a domain ``SAMPLE_BARN_ADDRESS_DOMAINS`` names). A
   missing password, a missing part or an address elsewhere stops the run
   here, before any write.
3. The old sample barn is removed. A re-run builds the barn again around
   today's anchor, so everything moves to the new day. This comes before the
   guard on sending goes up: removing a file is a request to the file store,
   which the guard would refuse, and the removal itself sends nothing.
4. Each pack whose switches are on is built, through the app's own routes,
   with tagging on and nothing able to leave the process.
5. After each pack, the notices it queued are delivered inside the app only.
   Each was stored already claimed, so a server running on the same database
   never gets to one first, and a message does not wait for its own
   (``sends.own_claims_not_waited_for``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from scripts.sample_barn import VERSION, kept, locks, packs, screens, sends, settings, tags, teardown
from scripts.sample_barn.cast import PARTS, Cast, CastError, address_problems, no_parts_problem
from scripts.sample_barn.clock import BARN_ZONE, Anchor
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import people


@dataclass
class Run:
    """What a pack is handed."""
    driver: Driver
    cast: Cast
    anchor: Anchor
    env: Mapping[str, str]
    database: Any                                   # the plain (blocking) database, for reading back only
    held: Any = None                                # sends.Held: the letters the app would have mailed, in memory
    made: Dict[str, Any] = field(default_factory=dict)      # what earlier packs left for later ones (ids by key)
    notes: List[str] = field(default_factory=list)          # things the report should say
    settle: Callable[[], int] = lambda: 0                   # deliver, in the app only, the notices queued so far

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
    app_env: str = ""                                              # the APP_ENV the run was given
    removed_first: Dict[str, int] = field(default_factory=dict)
    swept_first: Dict[str, int] = field(default_factory=dict)      # untagged rows the removal first swept
    kept_first: Dict[str, int] = field(default_factory=dict)       # the barn makers' rows the removal first kept
    left_first: Dict[str, int] = field(default_factory=dict)       # untagged rows that named the barn removed first
    plans_first: Dict[str, int] = field(default_factory=dict)      # untagged rows of a plan or comp that name it
    waiting: List[Tuple[str, str]] = field(default_factory=list)   # (slot, cast role) of makers waiting for a plan
    built: List[str] = field(default_factory=list)
    off: Dict[str, List[str]] = field(default_factory=dict)       # pack -> the switches that are off
    rows_off: List[int] = field(default_factory=list)              # screen rows left as gaps by a switch
    reads_off: List[str] = field(default_factory=list)             # reads of built rows that a switch leaves out
    left_out: List[str] = field(default_factory=list)              # pieces the cast leaves out on purpose
    rows: Dict[str, int] = field(default_factory=dict)             # tagged rows now in the database, by collection
    foreign: Dict[str, int] = field(default_factory=dict)          # writes that reached a row the seed did not make
    held: Dict[str, Any] = field(default_factory=dict)             # what was stopped from being sent
    notices_settled: int = 0
    notices_failed: int = 0                                        # the app gave up on these: nobody was told
    notices_waiting: int = 0
    notes: List[str] = field(default_factory=list)

    def lines(self) -> List[str]:
        out = [f"Sample barn {self.version}, anchored on {self.anchor}.",
               f"Ran with APP_ENV {self.app_env or 'not set'}."]
        if self.removed_first:
            out.append(f"Removed the previous sample barn first: {sum(self.removed_first.values())} rows.")
        out.extend(swept_lines(self.swept_first, "the previous sample barn"))
        out.extend(kept_lines(self.kept_first))
        out.extend(left_lines(self.left_first, "the previous sample barn"))
        out.extend(plans_lines(self.plans_first, everything=False))
        out.extend(waiting_lines(self.waiting))
        out.append("Packs built: " + (", ".join(self.built) or "none") + ".")
        for name, switches in sorted(self.off.items()):
            out.append(f"Pack not built (gap): {name}: off or missing in this environment: {', '.join(switches)}.")
        if self.rows_off:
            out.append("Screen rows left as gaps by a switch: " + ", ".join(str(row) for row in sorted(self.rows_off)) + ".")
        for line in self.reads_off:
            out.append(f"Screen read not available (gap): {line}.")
        for line in self.left_out:
            out.append(f"Left out by the cast: {line}.")
        out.append(f"Tagged rows: {sum(self.rows.values())} in {len(self.rows)} collections.")
        for name, count in sorted(self.rows.items()):
            out.append(f"  {name}: {count}")
        out.extend(foreign_lines(self.foreign))
        mail = self.held.get("mail_not_sent") or {}
        out.append(f"Sent: nothing. Mail the app would have sent and did not: {sum(mail.values())}. "
                   f"Outbound requests refused: {len(self.held.get('refused') or [])}.")
        out.append(sends.SCHEDULED_JOBS)
        out.append(f"Notices delivered inside the app only: {self.notices_settled}.")
        if self.notices_failed:
            out.append(f"Notices the app could not deliver and gave up on: {self.notices_failed}. Nobody was told "
                       f"what these say; the teardown removes them.")
        if self.notices_waiting:
            out.append(f"Notices still queued: {self.notices_waiting}. A running server delivers them when the seed's "
                       f"claim on them ends ({sends.NOTICE_LEASE_HOURS} hours after the seed last handled them); the "
                       f"teardown removes them.")
        out.extend(self.notes)
        return out


def swept_lines(swept: Mapping[str, int], whose: str = "the sample barn", *, would: bool = False) -> List[str]:
    """What a report says about the rows without the tag that a running
    server stored for a sample barn or a sample account, and that the sweep
    removed with it (``teardown.sweep``): how many, by collection. Counts
    only."""
    if not swept:
        return []
    verb = "would be removed" if would else "removed"
    return ([f"Rows without the tag stored by a running server for {whose} or one of its accounts, {verb} with "
             f"it: {sum(swept.values())} in {len(swept)} collections."]
            + [f"  {name}: {count}" for name, count in sorted(swept.items())])


def kept_lines(kept_rows: Mapping[str, int], *, would: bool = False) -> List[str]:
    """What a report says about the rows a refresh kept (``kept.keep_set``): how many, by collection."""
    if not kept_rows:
        return []
    verb = "would be kept" if would else "kept"
    return ([f"The barn makers' accounts and barns, {verb} for the next run (teardown --all removes them): "
             f"{sum(kept_rows.values())} rows in {len(kept_rows)} collections."]
            + [f"  {name}: {count}" for name, count in sorted(kept_rows.items())])


def plans_lines(plans: Mapping[str, int], *, everything: bool, would: bool = False) -> List[str]:
    """What a report says about the untagged rows of a plan or a comp that name a sample barn or account
    (``teardown.plans_left``): how many, by collection, and, where the barns and accounts were removed (``would``:
    would be, by a dry run), that a later run needs a new plan for its barn makers."""
    if not plans:
        return []
    if not everything:
        return ([f"Rows of a plan or a comp, without the tag, for the sample barns and accounts, left as they are: "
                 f"{sum(plans.values())} in {len(plans)} collections."]
                + [f"  {name}: {count}" for name, count in sorted(plans.items())])
    removed = ("would point at a barn or an account teardown --all would remove, and would be left as they are"
               if would else "point at a barn or an account just removed, left as they are")
    return ([f"Rows of a plan or a comp, without the tag, that {removed}: "
             f"{sum(plans.values())} in {len(plans)} collections. A later run signs the barn makers up "
             f"again, and each new account needs a new plan before its barn can be made where payment comes "
             f"before access."]
            + [f"  {name}: {count}" for name, count in sorted(plans.items())])


#: How a report begins its account of a run that stopped at the barn step.
WAITING = "Stopped at the barns' creation: the target asks for payment before access."


def waiting_lines(waiting: List[Tuple[str, str]]) -> List[str]:
    """What a report says about a run that stopped at the barn step (``people.WaitingForPlans``): which barn makers
    wait for a plan, by slot and the cast's role (one person a role: ``cast.check``), and what to do. Never by key:
    a key can be a name, and no name reaches a terminal."""
    if not waiting:
        return []
    return ([f"{WAITING} These barn makers have an account and no barn, and wait for a plan: "
             f"{len(waiting)}. Nothing was written past the barn step."]
            + [f"  the {slot} barn's maker: the cast's {role}" for slot, role in waiting]
            + ["Once a platform administrator has given each of them a plan, run the seed again with the same cast "
               "and settings: it signs them in, makes the barns and carries on."])


def left_lines(left: Mapping[str, int], whose: str = "the sample barn") -> List[str]:
    """What a report says about the rows a running server stored by itself
    for a sample barn or a sample account: how many, by collection, and
    that they are still there. Counts only."""
    if not left:
        return []
    return ([f"Rows without the tag that name {whose} or one of its accounts, stored by a running server and not "
             f"removed: {sum(left.values())} in {len(left)} collections."]
            + [f"  {name}: {count}" for name, count in sorted(left.items())])


def settle_notices(driver: Driver, database) -> int:
    """Deliver, inside the app only, every notice the seed's own rows queued.

    Each was stored already claimed (``sends.claim_new_notice``), so no
    running server has touched it. Dispatching it here with no mailer is what
    the app's own dispatcher does with a notice it has claimed where mail is
    not configured: the in-app notice is written and the notice is marked
    done. Returns how many were delivered: a notice the dispatcher put back
    unfinished is not one. It stays claimed by the seed
    (``sends.keep_notice_claim``), is tried again by the next call, and is
    counted by ``notices_waiting`` until it is done. Neither is a notice the
    dispatcher gave up on after its last try: the app marks that one done
    with an error in place of a channel, and ``notices_failed`` counts it."""
    import notifications
    from core.db import db

    waiting = [row["id"] for row in database[sends.NOTICE_COLLECTION].find(
        {**tags.TAG_FILTER, "dispatched_at": {"$exists": False}}, {"_id": 0, "id": 1}) if row.get("id")]

    async def settle() -> int:
        done = 0
        for event_id in waiting:
            event = await db[sends.NOTICE_COLLECTION].find_one({"id": event_id}, {"_id": 0})
            if event and not event.get("dispatched_at"):
                await notifications.dispatch_claimed(db, event, None)
                after = await db[sends.NOTICE_COLLECTION].find_one(
                    {"id": event_id}, {"_id": 0, "dispatched_at": 1, "dispatched_channels": 1})
                done += 1 if after and after.get("dispatched_at") and not _gave_up(after) else 0
        return done

    return driver.client.portal.call(settle) if waiting else 0


def _gave_up(notice: Mapping[str, Any]) -> bool:
    """The app's dispatcher marks a notice it could not deliver, after its
    last try, as done through the one channel ``error``."""
    return notice.get("dispatched_channels") == [NOTICE_FAILED_CHANNEL]


#: What ``notifications.dispatch_claimed`` writes as the channel of a notice it gave up on.
NOTICE_FAILED_CHANNEL = "error"


def notices_waiting(database) -> int:
    """Notices of the seed's that are still queued."""
    return database[sends.NOTICE_COLLECTION].count_documents({**tags.TAG_FILTER, "dispatched_at": {"$exists": False}})


def notices_failed(database) -> int:
    """Notices of the seed's that the app gave up on: marked done, delivered to nobody."""
    return database[sends.NOTICE_COLLECTION].count_documents(
        {**tags.TAG_FILTER, "dispatched_channels": [NOTICE_FAILED_CHANNEL]})


def _database_names(database) -> Any:
    """The databases the connected user may see, or None when the server
    will not say."""
    try:
        return database.client.list_database_names()
    except Exception:       # whatever the reason, the answer is "could not be read": the run is refused
        return None


def foreign_lines(foreign: Optional[Mapping[str, int]]) -> List[str]:
    """What a run wrote to rows it did not make, by collection: counts only. One line, or none."""
    if not foreign:
        return []
    return ["Rows the seed did not make were written to (the teardown cannot undo these): "
            + ", ".join(f"{name} x{count}" for name, count in sorted(foreign.items())) + "."]


class NotRemoved(RuntimeError):
    """The sample barn that was there could not be removed whole: ``files``
    of its files stayed, and so did their rows. Nothing new was built.

    The rest of that barn's rows were removed first: ``removed`` counts
    them, by collection, and ``swept`` the untagged rows the sweep took with
    them. ``left`` is the count of untagged rows that named
    that barn or one of its accounts, by collection. The barn and its
    accounts are gone by now, so no later run can count them: whoever stops
    here says it."""

    def __init__(self, files: int, left: Optional[Mapping[str, int]] = None,
                 removed: Optional[Mapping[str, int]] = None, swept: Optional[Mapping[str, int]] = None) -> None:
        self.files = files
        self.left: Dict[str, int] = dict(left or {})
        self.removed: Dict[str, int] = dict(removed or {})
        self.swept: Dict[str, int] = dict(swept or {})
        super().__init__(f"{files} files of the sample barn that was there could not be removed; their rows were kept")


class KeptNotEmpty(RuntimeError):
    """A barn a refresh kept holds rows that are not the sample's (``teardown.holds``), by slot then collection.
    Nothing was built: a barn is never filled on top of them.

    The refresh was done first: ``removed``, ``swept``, ``kept``, ``left`` and ``plans`` are its counts, by
    collection (``teardown.teardown``), filled in by ``seed``."""

    def __init__(self, held: Mapping[str, Mapping[str, int]]) -> None:
        self.held: Dict[str, Dict[str, int]] = {slot: dict(counts) for slot, counts in held.items()}
        self.removed: Dict[str, int] = {}
        self.swept: Dict[str, int] = {}
        self.kept: Dict[str, int] = {}
        self.left: Dict[str, int] = {}
        self.plans: Dict[str, int] = {}
        super().__init__("a kept barn holds rows that are not the sample's: " + "; ".join(
            f"the {slot} barn: " + ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
            for slot, counts in sorted(self.held.items())))

    def lines(self) -> List[str]:
        """What the script says when a run stops here: the stop, what to do, and what the refresh did. Counts and
        collection names only."""
        out = [f"Stopped before building anything: {self}.",
               "The removal sweeps only the collections it names; these rows are not among them, and a barn is never "
               "filled on top of rows that are not the sample's."]
        for slot, counts in sorted(self.held.items()):
            out.append(f"What the {slot} barn holds: {sum(counts.values())} rows in {len(counts)} collections.")
            out.extend(f"  {name}: {count}" for name, count in sorted(counts.items()))
        if any(ACCOUNTS in counts for counts in self.held.values()):
            out.append(f"Under {ACCOUNTS}: an account from outside the sample whose own barn is still a kept barn. "
                       "No removal takes an account: give it another barn of its own, or run teardown --all to start "
                       "again from new barn makers.")
        others = sorted({name for counts in self.held.values() for name in counts if name != ACCOUNTS})
        if others:
            out.append(f"Under {', '.join(others)}: rows that name a kept barn and that the removal does not take. A "
                       "collection joins the sweep only with a test of the seed's own. Until then, run teardown --all "
                       "to start again from new barn makers; those rows stay, naming a barn that is gone.")
        out.append(f"The rest of the previous sample barn was removed first: {sum(self.removed.values())} rows.")
        whose = "the previous sample barn"
        return (out + swept_lines(self.swept, whose) + kept_lines(self.kept) + left_lines(self.left, whose)
                + plans_lines(self.plans, everything=False))


#: Where the app keeps accounts: an outside account a kept barn holds is counted here.
ACCOUNTS = "users"


def require_kept_empty(database) -> None:
    """Each barn a refresh kept holds nothing but what the sample keeps in it (``teardown.holds``). Raises
    ``KeptNotEmpty`` naming each collection and count; called once the removal is done and before anything is
    built."""
    held = {maker.slot: teardown.holds(database, maker.barn_id) for maker in kept.makers(database).values()
            if maker.barn_id}
    held = {slot: counts for slot, counts in held.items() if counts}
    if held:
        raise KeptNotEmpty(held)


class NoFileStore(RuntimeError):
    """This shell's settings give the app no file store that removes a file."""


#: What to do about files that stayed. Said by the script after a seed or a teardown that left some.
FILES_LEFT_HINT = ("A file is removed through the app's file store as this shell's settings name it. With no store "
                   "named, or one named incompletely, no file can be removed. Run the teardown again from a shell "
                   "whose settings name the store the files are in.")


def app_file_remover() -> Callable[[str], None]:
    """A function that removes one stored file by its key, through the app's
    own store (``storage.get_provider``): whichever store this shell's
    settings name, which is the one a file uploaded through the app went to.
    The store is not asked for until there is a file to remove.

    Where no store is named, or a named store's settings are incomplete, the
    app falls back without a word to its local stand-in, whose delete removes
    nothing. That is not a removal: the function raises ``NoFileStore``, so
    the file is counted as not removed and its row is kept."""
    def remove(key: str) -> None:
        import asyncio

        import storage

        store = storage.get_provider()
        if isinstance(store, storage.LocalDevStorage):
            raise NoFileStore("the app has no file store in this shell: its stand-in removes nothing")
        asyncio.run(store.delete(key))
    return remove


def require_addresses(cast: Cast, env: Mapping[str, str]) -> None:
    """Every address in the cast is at a domain the run's settings name
    (``cast.address_problems``), whatever built the cast. Raises
    ``CastError`` naming the setting and the places; nothing has been
    written."""
    problems = address_problems(cast.addresses, env)
    if problems:
        raise CastError(problems)


def require_locks(env: Mapping[str, str], database) -> None:
    """Every lock, before a write: the environment's two, the connected
    database being the one they checked, then both again of the server."""
    locks.require_unlocked(env)
    locks.require_same_database(env, database.name)
    locks.require_server_unlocked(env, _database_names(database))


def require_parts(cast: Cast, env: Mapping[str, str]) -> None:
    """Every part a pack of this run needs is in the cast. A part left out
    on purpose is there too, with the value null. Raises ``CastError``
    naming each part that is missing; nothing has been written."""
    needed = [(part, pack) for part, pack in _parts_of(packs.to_build(env)) if not cast.has_part(part)]
    missing = [f"parts.{part} is missing: the {pack} pack needs it (to leave it out on purpose, give it "
               f"the value null)" for part, pack in needed]
    if needed and not cast.parts:
        missing.insert(0, no_parts_problem(part for part, _ in needed))
    if missing:
        raise CastError(missing)


def _parts_of(built) -> List[Tuple[str, str]]:
    """Each part the packs ``built`` read, once, with the first of them to read it, in build order. Some parts are
    read by more than one pack (the lesson trainer teaches the lessons, the group lesson and the show)."""
    found: Dict[str, str] = {}
    for pack in built:
        for part in pack.PARTS:
            found.setdefault(part, pack.NAME)
    return list(found.items())


def left_out(cast: Cast, built: List[str]) -> List[str]:
    """The parts the cast leaves out on purpose, of the packs that were
    built: one line each, however many packs read it, naming the part, the
    first pack to read it and what it is."""
    return [f"parts.{part} (the {pack} pack): {PARTS[part].what}"
            for part, pack in _parts_of(pack for pack in packs.all_packs() if pack.NAME in built)
            if cast.left_out(part)]


def seed(client, database, env: Mapping[str, str], cast: Cast, anchor: Anchor, *,
         delete_file: Optional[Callable[[str], Any]] = None) -> Report:
    """Build the sample barn in ``database`` through ``client`` (the app).

    ``database`` is the plain (blocking) handle on the same database the app
    writes to. Raises ``locks.Refused``, ``settings.MissingSetting``,
    ``cast.CastError`` (a part a pack needs is missing, or an address is at
    a domain the settings do not name), ``kept.Unverified`` (the rows do not
    agree which barn a barn maker made: ``kept.recover``) or
    ``driver.StepFailed``; nothing is written before the first four can. A run that stops part way, on a
    refused step or on an error nobody expected, carries on that error as
    ``foreign`` the count of its writes that reached rows it did not make,
    by collection, as a finished run's report does: the teardown cannot
    undo those.

    The sample barn that was there is removed first, its files through
    ``delete_file``, but the barn makers' accounts and barns, which this
    refresh keeps (``kept.keep_set``). Where a file cannot be removed (or no
    way to remove one was given) its row stays, and the run stops there with
    ``NotRemoved``: a barn is never built on top of what is left. A kept barn
    that still holds rows that are not the sample's stops the run there too,
    with ``KeptNotEmpty``, before anything is built.

    Where the target asks for payment before access and a barn maker's
    account has no plan yet, the barn step (``packs/people``) is refused at
    the barn's creation. Once both barn makers have been tried, the run stops
    there, cleanly: the report's ``waiting`` names them, by slot and the cast's
    role, and nothing past the barn step was written. The next run, once they have
    their plans, signs them in and carries on.
    """
    require_locks(env, database)
    settings.require_none_retired(env)
    settings.require_passwords([person.key for person in cast.sign_ins()], env)
    require_parts(cast, env)
    require_addresses(cast, env)

    report = Report(version=VERSION, anchor=anchor.today.isoformat(), app_env=(env.get("APP_ENV") or "").strip())
    # Before the guard on sending: the file store is reached over the network, which the guard refuses.
    removed = teardown.teardown(database, delete_file=delete_file)
    report.removed_first = removed["rows"]
    report.swept_first = removed["swept"]
    report.kept_first = removed["kept"]
    report.left_first = removed["left"]
    report.plans_first = removed["plans"]
    if removed["files_failed"]:
        raise NotRemoved(removed["files_failed"], removed["left"], removed["rows"], removed["swept"])
    try:
        require_kept_empty(database)
    except KeptNotEmpty as held:
        held.removed, held.swept, held.kept = dict(removed["rows"]), dict(removed["swept"]), dict(removed["kept"])
        held.left, held.plans = dict(removed["left"]), dict(removed["plans"])
        raise
    with sends.nothing_leaves() as held, sends.own_claims_not_waited_for(), tags.tagging(
            database.name, on_insert=sends.claim_new_notice, on_update=sends.keep_notice_claim) as tally:
        run = Run(driver=Driver(client, cast.private_words()), cast=cast, anchor=anchor, env=env,
                  database=database, held=held)

        def settle() -> int:
            done = settle_notices(run.driver, database)
            report.notices_settled += done
            return done

        run.settle = settle
        try:
            try:
                _build_packs(run, report, env)
            finally:
                # A run that stops half way still delivers what it queued, in the app only.
                settle()
                report.notices_waiting = notices_waiting(database)
                report.notices_failed = notices_failed(database)
        except people.WaitingForPlans as waiting:
            # A clean stop at the barn step: the report says who waits, and the next run carries on.
            report.waiting = list(waiting.waiting)
        except Exception as stopped:
            _carry_foreign(stopped, tally.foreign)
            raise
        report.foreign = dict(tally.foreign)
        report.held = held.summary()
        report.notes = list(run.notes)
    report.rows_off = [row for row in report.rows_off
                       if not any(row in pack.ROWS for pack in packs.all_packs() if pack.NAME in report.built)]
    built_rows = [row for row in screens.supplied_rows()
                  if any(row in pack.ROWS for pack in packs.all_packs() if pack.NAME in report.built)]
    report.reads_off = screens.reads_off(screens.row_reads(built_rows), env)
    report.left_out = left_out(cast, report.built)
    report.rows = teardown.count_tagged(database)
    return report


def _build_packs(run: Run, report: Report, env: Mapping[str, str]) -> None:
    """Build each pack whose switches are on and whose needed packs were built, in order. A pack that is not
    built says, where it has words for it, what that leaves out (``not_built``)."""
    for pack in packs.all_packs():
        off = packs.switches_off(pack, env)
        missing = [name for name in getattr(pack, "NEEDS", ()) if name not in report.built]
        if off or missing:
            report.off[pack.NAME] = [str(switch) for switch in off] + [f"pack {name}" for name in missing]
            report.rows_off.extend(row for row in pack.ROWS if row not in report.rows_off)
            for line in getattr(pack, "not_built", lambda cast: [])(run.cast):
                run.note(line)
            continue
        pack.build(run)
        report.built.append(pack.NAME)
        run.settle()


def _carry_foreign(stopped: BaseException, foreign: Mapping[str, int]) -> None:
    """Put on the error that stopped a run the count of its writes to rows it did not make, by collection, so
    whoever reports the stop can say it (``foreign_lines``). Counts only."""
    try:
        stopped.foreign = dict(foreign)
    except AttributeError:      # an error that takes no attribute: there is then no count to say
        pass


def remove(database, env: Mapping[str, str], *, delete_file=None, dry_run: bool = False,
           everything: bool = False) -> Dict[str, Any]:
    """Remove the sample barn from ``database``: every tagged row and the
    files those rows name, but the barn makers' accounts and barns, which a
    refresh keeps (``kept.keep_set``); with ``everything``, those too. Every
    lock first, as for a seed. Without ``everything``, a barn the app made and
    the seed did not record is recorded and kept first, or (``dry_run``) only
    counted as kept; where the rows do not agree which barn that is,
    ``kept.Unverified`` is raised before anything is removed or written."""
    require_locks(env, database)
    settings.require_none_retired(env)
    return teardown.teardown(database, delete_file=delete_file, dry_run=dry_run, everything=everything)


def seeded_for(database) -> Optional[date]:
    """The day the sample barn in ``database`` was seeded for, at the barn:
    the day of the urgent job the ``today`` pack sets, whose window is that
    whole day. None where there is no such job: the ``today`` pack did not
    run to its end (the herd pack's feed tasks, which follow the app's clock,
    may be there all the same), or the barn was seeded by a version whose
    urgent job has another title."""
    from scripts.sample_barn.packs import today as today_pack
    row = database.tasks.find_one({**tags.TAG_FILTER, "category": "custom", "priority": "critical",
                                   "title": today_pack.urgent_job()["title"]}, {"_id": 0, "scheduled_at": 1})
    if not row or not row.get("scheduled_at"):
        return None
    value = row["scheduled_at"]
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if when.tzinfo is None:                   # the driver hands a stored date back without its zone: it is UTC
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(BARN_ZONE).date()


def seeded_today(database, today: date) -> bool:
    """Whether the sample barn in ``database`` was seeded for ``today``. Where
    no day can be read the answer is yes, so no read is held back: the reads
    that follow the app's clock are made, and on a barn seeded for another
    day they report what they lack instead of being named as not read."""
    seeded = seeded_for(database)
    return seeded is None or seeded == today


def check(client, database, env: Mapping[str, str], cast: Cast, *, today: bool = True) -> List[str]:
    """Sign in as each sample person and call the reads behind each supplied
    screen and each home, then look at where the horses that live outdoors
    are shown. A sign-in stores a session row, so every lock comes first,
    the rows are tagged, and nothing can leave. Returns the problems, each
    naming a role and a route. A read behind a switch that is off in ``env``
    is not made (``screens.reads_off`` lists those), nor one whose part the
    cast leaves out (``screens.reads_left_out``), nor one that depends on a
    piece the cast does not let be built (``screens.reads_not_built``: the
    weekly lessons, the group opening or date, the show or its full
    division). ``today`` says the barn was
    seeded for the day this runs (the script asks ``seeded_today``); where it
    was not, the reads that follow the app's clock are not made."""
    require_locks(env, database)
    settings.require_none_retired(env)
    settings.require_passwords([person.key for person in cast.sign_ins()], env)
    require_addresses(cast, env)
    with sends.nothing_leaves(), tags.tagging(database.name, on_insert=sends.claim_new_notice, on_update=sends.keep_notice_claim):
        reads = screens.home_reads(cast) + screens.row_reads(screens.supplied_rows())
        driver = Driver(client, cast.private_words())

        def password_for(key: str) -> str:
            return settings.password_for(key, env)

        return (screens.problems(driver, cast, password_for, reads, env, today=today)
                + screens.outdoor_problems(driver, cast, password_for, env))
