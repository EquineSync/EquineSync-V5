"""Seed, or remove, the sample barn: a fully populated, fictional barn for
marketing screenshots.

    python backend/scripts/seed_sample_barn.py seed --cast PATH
    python backend/scripts/seed_sample_barn.py check --cast PATH
    python backend/scripts/seed_sample_barn.py teardown [--all] [--dry-run]
    python backend/scripts/seed_sample_barn.py status

This is not ``seed_demo_account.py`` and shares nothing with it.

It never runs against production, and no option makes it. Two locks are
checked before the app is imported or a connection is opened
(``scripts/sample_barn/locks.py``): the environment must not be production,
and ``SAMPLE_BARN_DATABASE`` must name the same database as ``DB_NAME``, which
must be the staging database or a database on this machine. Both are then
asked again of the server that was reached, before the app is imported and
before anything is written: a server that holds a production database is
refused, and so is a server the URL names as remote that does not already hold
the target.

The cast (the people and horses) is input: a JSON file named with ``--cast``.
None is kept in this repository except a test fixture. Passwords come from
``SAMPLE_BARN_PASSWORD``. Every address in the cast must be at a domain
``SAMPLE_BARN_ADDRESS_DOMAINS`` names (comma-separated), and every phone
number in it must be one of 555-0100 to 555-0199. A missing cast, password or
domain setting, or an address or number outside those, stops the run before
anything is written, and the message names what is missing or where, never a
value.
Nothing is printed about a person, a password or a connection.

``seed`` removes the previous sample barn and builds it again around today's
date at the barn, so a re-run moves every date to the new day. ``teardown``
removes every row the seed tagged and the files those rows name, but the two
barn makers' accounts and the barns they made, which a refresh keeps (the
seed's own removal does the same): where the target asks for payment before
access, those accounts get their plan from a platform administrator, outside
the seed, and the plan lives on the barn. ``teardown --all`` removes those
too; neither ever removes a row of a plan or a comp that the seed did not
write. Both then sweep, from a fixed list of collections, the rows without
the tag that a running server stored for a barn the seed made. ``status``
counts the tagged rows. Both also count, by collection, the rows without the
tag that name a sample barn or a sample account and stay, the rows of a plan
or a comp apart. ``check`` signs in as each sample person and calls the read
routes behind each screen and each home; it writes only what a sign-in
writes, and names a role and a route where an answer is an error, an empty
list or a missing value.

Where the target asks for payment before access, the first ``seed`` signs the
two barn makers up, meets the refusal at each barn's creation and stops there,
having written nothing else: it names, by slot and role, the barn makers who wait
for a plan, and exits with status 3. Once a platform administrator has given
each a plan, the same command signs them in and carries on.

A run can stop after the app made a barn and before the seed recorded it.
``seed`` and ``teardown`` then record that barn and keep it, where the barn
maker's account and one tagged barn agree on it; ``teardown --dry-run`` and
``status`` only count it as kept. Where they do not agree, each of the four
stops before removing or writing anything, names the slot and how many barns
name the account as their creator, and exits with status 1.

Run it with the same feature switches the target service runs with: a pack
whose switch is off here is not built, and is reported as a gap.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from scripts.sample_barn import cast as cast_file     # noqa: E402  (none of these imports the app)
from scripts.sample_barn.driver import StepFailed     # noqa: E402
from scripts.sample_barn.kept import Unverified       # noqa: E402
from scripts.sample_barn.run import (FILES_LEFT_HINT, KeptNotEmpty, NotRemoved, foreign_lines,  # noqa: E402
                                     left_lines, swept_lines)
from scripts.sample_barn import clock, gaps, locks, sends, settings   # noqa: E402
from scripts.sample_barn.packs.people import NotKept   # noqa: E402

REFUSED, FAILED = 2, 1
#: A seed that stopped at the barns' creation, as it should where the target asks for payment before access: not a
#: failure, and not a barn either.
WAITING = 3
PAYMENT_ASKED = 402      # the app's answer where payment comes before access


def _arguments(argv):
    parser = argparse.ArgumentParser(description="Seed or remove the sample barn. Never production.")
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("seed", help="remove the previous sample barn, then build it around today's date")
    seed.add_argument("--cast", help="the cast file (JSON): the people and horses to build the barn from")
    check = commands.add_parser("check", help="sign in as each sample person and call the read routes behind each screen")
    check.add_argument("--cast", help="the cast file the barn was seeded from")
    teardown = commands.add_parser("teardown", help="remove every tagged row and the files those rows name, but the "
                                                    "barn makers' accounts and barns")
    teardown.add_argument("--all", action="store_true", dest="everything",
                          help="remove the barn makers' accounts and barns too")
    teardown.add_argument("--dry-run", action="store_true", help="count what would be removed; remove nothing")
    commands.add_parser("status", help="count the tagged rows now in the database")
    return parser.parse_args(argv)


def _load_settings_file() -> None:
    """Read backend/.env the way the app does: a value already set wins."""
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env")


def _database(env):
    """The plain (blocking) handle on the database the environment's locks
    passed, once the server itself has passed them too."""
    from pymongo import MongoClient
    from scripts.sample_barn import run
    database = MongoClient(env["MONGO_URL"], serverSelectionTimeoutMS=15000)[env["DB_NAME"]]
    run.require_locks(env, database)
    return database


def _require_parts(cast, env) -> None:
    """A part a pack of this run needs and the cast does not have stops the run here, before anything is
    connected to."""
    from scripts.sample_barn import run
    run.require_parts(cast, env)


def _seed(env, cast_path) -> int:
    cast = cast_file.load(cast_path, env)
    settings.require_passwords([person.key for person in cast.sign_ins()], env)
    _require_parts(cast, env)

    database = _database(env)

    # From here the app is loaded. Outside services are blanked first, so the app's own "not configured"
    # branches run, and its start-up (which would start its background jobs) is never run.
    sends.quiet_environment(env)
    env["RATE_LIMIT_ENABLED"] = "false"
    # The app logs as it works, and what it logs can name a person. A seed run prints its own report and nothing
    # else; a step the app refuses is reported by its route and answer code.
    logging.disable(logging.CRITICAL)
    from core.db import db as app_database
    locks.require_same_database(env, app_database.name)
    from server import app
    from scripts.sample_barn import driver, run

    with driver.open_app(app) as client:
        report = run.seed(client, database, env, cast, clock.anchor_now(), delete_file=run.app_file_remover())
    for line in report.lines():
        print(line)
    if report.waiting:
        return WAITING
    print("Gaps: what the app cannot produce, so the sample barn does not show it.")
    for line in gaps.lines():
        print(f"  {line}")
    return 0


def _check(env, cast_path) -> int:
    cast = cast_file.load(cast_path, env)
    settings.require_passwords([person.key for person in cast.sign_ins()], env)
    _require_parts(cast, env)
    database = _database(env)
    sends.quiet_environment(env)
    env["RATE_LIMIT_ENABLED"] = "false"
    logging.disable(logging.CRITICAL)
    from core.db import db as app_database
    locks.require_same_database(env, app_database.name)
    from server import app
    from scripts.sample_barn import driver, run, screens

    # The day the barn was seeded for is read from the barn, not assumed: on a later day what was due is overdue,
    # and the reads that follow the app's clock are not made.
    on_the_day = run.seeded_today(database, clock.anchor_now().today)
    with driver.open_app(app) as client:
        found = run.check(client, database, env, cast, today=on_the_day)
    reads = screens.home_reads(cast) + screens.row_reads(screens.supplied_rows())
    off = screens.reads_off(reads, env)
    left = screens.reads_left_out(reads, cast)
    not_built = screens.reads_not_built([entry for entry in reads if not screens.reads_off([entry], env)], cast)
    wanted = [entry for entry in reads
              if not screens.reads_off([entry], env) and not screens.reads_left_out([entry], cast)
              and not screens.reads_not_built([entry], cast)]
    # On another day the reads that follow the app's clock are not made either: they are named, not counted.
    held_back = [] if on_the_day else screens.reads_another_day(wanted)
    made = [(label, read) for label, read in wanted if on_the_day or not read.at_today]
    rows = [row for row in screens.supplied_rows() if any(label == f"row {row}" for label, _ in made)]
    print(f"Checked {len(made)} reads behind rows {', '.join(str(row) for row in rows)} and the homes of "
          f"{len(cast.sign_ins())} sign-ins, and where {len(cast.outdoors())} horses that live outdoors are shown.")
    for line in off:
        print(f"  Not read (gap): {line}.")
    for line in left:
        print(f"  Not read: {line}.")
    for line in not_built:
        print(f"  Not read: {line}.")
    for label, read in made:
        if read.at_today:
            print(f"  Read for today: {label}: {read.role} GET {read.path} follows the app's clock and holds on "
                  f"the day the barn was seeded for; on a later day, seed again before a capture.")
    for line in held_back:
        print(f"  Not read: {line}. The barn was seeded for another day; seed again before a capture.")
    for problem in found:
        print(f"  {problem}")
    print("Every read answered and held what its screen shows." if not found else f"{len(found)} problems.")
    return FAILED if found else 0


def _teardown(env, dry_run: bool, everything: bool = False) -> int:
    from scripts.sample_barn import run
    removed = run.remove(_database(env), env, delete_file=run.app_file_remover(), dry_run=dry_run,
                         everything=everything)
    verb = "Would remove" if dry_run else "Removed"
    print(f"{verb} {sum(removed['rows'].values())} rows in {len(removed['rows'])} collections "
          f"and {removed['files']} files.")
    for name, count in sorted(removed["rows"].items()):
        print(f"  {name}: {count}")
    for line in run.swept_lines(removed["swept"], would=dry_run):
        print(line)
    for line in run.kept_lines(removed["kept"], would=dry_run):
        print(line)
    for line in run.left_lines(removed["left"]):
        print(line)
    for line in run.plans_lines(removed["plans"], everything=everything, would=dry_run):
        print(line)
    if removed["files_failed"]:
        print(f"{removed['files_failed']} files could not be removed; their rows were kept. {run.FILES_LEFT_HINT}")
        return FAILED
    return 0


def _status(env) -> int:
    from scripts.sample_barn import kept, run, teardown
    database = _database(env)
    counts = teardown.count_tagged(database)
    print(f"Tagged rows: {sum(counts.values())} in {len(counts)} collections.")
    for name, count in sorted(counts.items()):
        print(f"  {name}: {count}")
    # What a refresh would sweep and what it would leave, counted as a dry run counts them: nothing is removed.
    try:
        would = teardown.teardown(database, dry_run=True)
    except kept.Unverified as unverified:
        for line in unverified.lines(would=True):
            print(line)
        return FAILED
    for line in (run.kept_lines(would["kept"], would=True) + run.swept_lines(would["swept"], would=True)
                 + run.left_lines(would["left"])):
        print(line)
    for line in run.plans_lines(would["plans"], everything=False):
        print(line)
    return 0


def main(argv=None) -> int:
    arguments = _arguments(sys.argv[1:] if argv is None else argv)
    _load_settings_file()
    env = os.environ
    try:
        locks.require_unlocked(env)
    except locks.Refused as refused:
        print(f"Refused: {refused}. Nothing was read or written.")
        return REFUSED
    try:
        if arguments.command != "status":
            settings.require_none_retired(env)
        if arguments.command == "seed":
            return _seed(env, arguments.cast)
        if arguments.command == "check":
            return _check(env, arguments.cast)
        if arguments.command == "teardown":
            return _teardown(env, arguments.dry_run, arguments.everything)
        return _status(env)
    except locks.Refused as refused:
        # Past the environment's locks. The server has been asked which databases it holds, and nothing else.
        print(f"Refused: {refused}. Nothing was written.")
        return REFUSED
    except (settings.MissingSetting, settings.RetiredSetting) as missing:
        print(f"Stopped before writing anything: {missing}.")
        return REFUSED
    except NotKept as wrong:
        print(f"Stopped at the barns' creation: {wrong}. Every row the seed made so far is tagged. To start again "
              f"from new accounts, run teardown --all: each barn maker then needs a new plan where payment comes "
              f"before access.")
        return FAILED
    except KeptNotEmpty as held:
        for line in held.lines():
            print(line)
        return FAILED
    except Unverified as unverified:
        for line in unverified.lines():
            print(line)
        return FAILED
    except NotRemoved as left:
        print(f"Stopped before building anything: {left}. {FILES_LEFT_HINT}")
        print(f"The rest of the previous sample barn was removed first: {sum(left.removed.values())} rows.")
        whose = "the previous sample barn"
        for line in swept_lines(left.swept, whose) + left_lines(left.left, whose):
            print(line)
        return FAILED
    except StepFailed as failed:
        print(f"Stopped part way: {failed}. Every row the seed made so far is tagged; run the teardown, or the seed "
              f"again.")
        for line in foreign_lines(failed.foreign):
            print(line)
        if failed.status == PAYMENT_ASKED:
            print("The app asked for payment before access at that step. Where the target does that for barn "
                  "owners, a barn made by sign-up cannot be made or managed until it has a plan, and the seed "
                  "never pays, comps a plan or changes a setting. The gap list says what each sample person "
                  "meets:")
            for line in gaps.gate_lines():
                print(f"  {line}")
        return FAILED
    except cast_file.CastError as wrong:
        print("Stopped before writing anything. The cast file:")
        for problem in wrong.problems:
            print(f"  {problem}")
        return REFUSED
    except Exception as unexpected:
        # What an error says can hold a name from the cast, a host or a setting's value, and a traceback prints
        # it. So an error nobody expected is reported by its kind and by where it was raised, and no more.
        print(f"Stopped on an error the seed did not expect: {type(unexpected).__name__}, raised at "
              f"{_raised_at(unexpected)}. What the error said is not shown: it can hold a name, an address or "
              f"a connection. Any row the seed made so far is tagged; run the teardown, or the seed again.")
        for line in foreign_lines(getattr(unexpected, "foreign", None)):
            print(line)
        return FAILED


def _raised_at(error: BaseException) -> str:
    """Where ``error`` was raised: the file (from the repository's backend folder where it is one of its own,
    by its name alone otherwise), the line and the function. Never a path on this machine."""
    import traceback
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return "an unknown place"
    frame = frames[-1]
    try:
        place = Path(frame.filename).resolve().relative_to(BACKEND).as_posix()
    except ValueError:
        place = Path(frame.filename).name
    return f"{place} line {frame.lineno} (in {frame.name})"


if __name__ == "__main__":
    sys.exit(main())
