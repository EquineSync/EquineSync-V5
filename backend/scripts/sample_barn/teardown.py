"""Remove the sample barn: every tagged row in every collection, and the
files those rows point at, but what a refresh keeps; then sweep.

The teardown selects by the tag (``tags.TAG_FILTER``). It never selects by
name, email, barn or any other look: a row that only looks like a sample row
is not a sample row. It does not read the seed's version either, so rows left
by an older seed go too.

A refresh (the removal a seed run starts with, and the ``teardown`` command
without ``--all``) keeps the barn makers' accounts and barns
(``kept.keep_set``, the one exception): where payment comes before access, a
barn's plan is given to its maker outside the seed, and lives on the barn.
``everything`` (``teardown --all``) removes those rows too. Neither ever
removes an untagged row of a plan or a comp (``PLAN_COLLECTIONS``), nor an
audit row.

Files first, rows second: a file is found through its row, so the row must
still be there when the file is removed.

A server that runs against the sample barn stores rows of its own for it (a
task it makes from a schedule, a session when someone signs in at capture).
Those rows carry no tag. After the tagged rows go, the sweep takes some of
them: from one fixed list of collections (``SWEPT``), the rows that name a
barn the seed made, kept or not, the correction records of the swept rows
in such a barn (``CORRECTIONS``), and the sessions of the accounts that were
removed. The sweep never takes a barn, a plan or a comp, an account or an
audit row, and never a row the keep set names (a barn maker's own
membership of a kept barn), with the tag or without. The rest
of the untagged rows that name a sample barn or account stay, and are
counted (``count_left``), the rows of a plan or a comp apart
(``plans_left``). Counts only; no id and no text of such a row is returned.

The correction records of the tagged riders and accounts the teardown
removes (``TAGGED_TARGETS``) carry no tag either. They go by the ids of those
rows, read before the rows go: once before the rows, so a run that stops
part-way finds the rows and their ids again, and once after, so one a running
server saved in between goes too. Counted with the sweep's.

Before a run fills a kept barn it checks that the barn holds nothing of its
own (``holds``).

Uses the plain (blocking) database driver so it runs the same from the script
and from a test, and leaves no trace of its own: it writes no audit row.
"""
from __future__ import annotations

from typing import Any, Callable, Collection, Dict, Iterable, List, Mapping, Optional

from scripts.sample_barn import kept
from scripts.sample_barn.tags import TAG_FIELD, TAG_FILTER

#: Fields a row uses to point at a stored file. A tagged row holding one of
#: these names a file the seed uploaded.
STORAGE_KEY_FIELDS = ("storage_key", "document_key")

#: How a row names the barn or the account it belongs to, and the collection whose tagged rows are the sample
#: barns and the sample accounts. This is the whole of what "names a sample barn or account" means.
NAMED_BY = {"barn_id": "barns", "user_id": "users"}

#: The collections that hold a plan or a comp. No untagged row of these is ever removed, the sweep's list names
#: none of them, and what is left of them is counted apart (``plans_left``).
PLAN_COLLECTIONS = ("account_subscriptions", "account_usage_limits", "billing_actions", "subscriptions")
#: Where a plan's or a comp's row names a barn and where it names an account (measured on the app's comp and barn
#: creation). A comp of a person's plan also makes the account's own workspace, a ``barns`` row that names the
#: account as its owner: it is counted with them.
PLAN_NAMED_BY = {"account_subscriptions": {"barn": ("account_id",)},
                 "account_usage_limits": {"barn": ("account_id",)},
                 "billing_actions": {"barn": ("barn_id",), "account": ("owner_user_id",)},
                 "subscriptions": {"barn": ("barn_id",), "account": ("owner_user_id",)},
                 "barns": {"account": ("owner_user_id",)}}
#: The app's audit trail: append-only. Never removed untagged; never swept. A refresh keeps the tagged rows of how a
#: kept barn was made (``kept.MADE_AUDIT``).
AUDIT = kept.AUDIT

#: The collections the sweep takes rows from: those that name a barn the seed made (``barn_id``). One list, in one
#: place, and a collection joins it only with a test (``tests/test_sample_barn_teardown.py`` runs one for each).
#: They are what the seed builds and a capture or the server's own jobs add to: the barn's horses, its places and
#: stall board, its invitations and their claims, the memberships of accounts that joined it, its tasks (the server
#: makes them from the seed's schedules) and their events, completions and missed-care records, its messages and
#: their outcomes, and the notices that name it. Never a barn, a plan or a comp, an account or an audit row. The
#: store of staff notes is not among them: only the app's own two routes for it touch it.
SWEPT = ("account_memberships", "care_misses", "facility_locations", "horses", "invitation_destination_claims",
         "invites", "locations", "message_recipient_outcomes", "messages", "notifications", "onboarding_progress",
         "stall_assignments", "task_completions", "task_events", "tasks")

#: The app's common correction records (``core.corrections.COLLECTION``; FF-43-R004). A record goes when the record it
#: corrects goes (the owner, 20 Dec 2026, #1672), so the sweep takes the untagged records of a type whose rows it takes
#: (``CORRECTED_TYPES``) whose corrected record is in a barn the seed made (``target.barn_id``). Named here, as the
#: sweep's other collections are; a test pins the name to the app's.
CORRECTIONS = "correction_records"
#: The types of record whose correction records the sweep takes, and the swept collection that holds each: widened as
#: each kind moves onto the common records (PR 3b: a message's; PR 3c: a care-task outcome's task completion).
CORRECTED_TYPES = {"message": "messages", "task_completion": "task_completions"}
#: The types of record the teardown removes only as tagged rows, and the collection that holds each: the riders the
#: lessons pack makes (a barn age's, PR 3d) and the sample accounts (a date of birth's, PR 3e). Their correction records
#: go with them, matched by the target's type and id, before the rows (the lead, #1672): a run that stops part-way
#: still finds the tagged rows, and their ids, the next time. A row a refresh keeps keeps its records.
TAGGED_TARGETS = {"rider": "riders", "user": "users"}

#: Where the app keeps an account's membership of a barn. A barn maker's own membership of a kept barn is in the keep
#: set, and never swept, with the tag or without; another account's membership of it is swept.
MEMBERSHIPS = kept.MEMBERSHIPS

#: Sessions: the sweep takes those of the accounts the teardown removed, by ``user_id``. A kept barn maker's
#: sessions are left to expire.
SESSIONS = "refresh_tokens"

#: What a kept barn may hold of its own when a run fills it, by collection: none of these is counted by ``holds``.
#: The barn's own row names it by ``id``; its plan's rows and its audit trail stay by design; and the seed's record.
#: Accounts are counted: no removal takes one, and an account from outside that joined the barn keeps it while its
#: membership goes, so where its own barn (``barn_id``) is still the kept barn, the barn holds it.
NOT_HELD = frozenset({"barns", AUDIT, kept.COLLECTION, *PLAN_COLLECTIONS})


def _collections(database) -> List[str]:
    return sorted(name for name in database.list_collection_names() if not name.startswith("system."))


def _removed(name: str, keep: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    """The rows of collection ``name`` the teardown removes: the tagged rows, but those ``keep`` keeps."""
    if name in keep:
        return {"$and": [dict(TAG_FILTER), {"$nor": [dict(keep[name])]}]}
    return dict(TAG_FILTER)


def stored_file_keys(database, keep: Optional[Mapping[str, Mapping[str, Any]]] = None) -> List[str]:
    """The storage keys held by the tagged rows the teardown removes (all of them, without ``keep``), in a stable
    order."""
    keys = set()
    for name in _collections(database):
        selector = {"$and": [_removed(name, keep or {}),
                             {"$or": [{field: {"$type": "string"}} for field in STORAGE_KEY_FIELDS]}]}
        projection = {field: 1 for field in STORAGE_KEY_FIELDS}
        for row in database[name].find(selector, projection):
            for field in STORAGE_KEY_FIELDS:
                value = row.get(field)
                if isinstance(value, str) and value:
                    keys.add(value)
    return sorted(keys)


def count_tagged(database) -> Dict[str, int]:
    """Tagged rows by collection (collections with none are left out)."""
    counts: Dict[str, int] = {}
    for name in _collections(database):
        found = database[name].count_documents(dict(TAG_FILTER))
        if found:
            counts[name] = found
    return counts


def count_kept(database, keep: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Dict[str, int]:
    """The tagged rows a refresh keeps (``kept.keep_set``), by collection."""
    keep = kept.keep_set(database) if keep is None else keep
    counts: Dict[str, int] = {}
    for name, selector in sorted(keep.items()):
        found = database[name].count_documents({"$and": [dict(TAG_FILTER), dict(selector)]})
        if found:
            counts[name] = found
    return counts


def sample_ids(database) -> Dict[str, List[str]]:
    """The ids of the tagged barns and of the tagged accounts, by the field
    another row names them with, and the barns and accounts the seed
    recorded for its barn makers (``kept``). Read before the tagged rows go:
    afterwards nothing says which barns and accounts were the sample's."""
    found: Dict[str, List[str]] = {}
    makers = kept.makers(database).values()
    recorded = {"barn_id": {maker.barn_id for maker in makers if maker.barn_id},
                "user_id": {maker.user_id for maker in makers}}
    for field, collection in NAMED_BY.items():
        ids = {row.get("id") for row in database[collection].find(dict(TAG_FILTER), {"id": 1})} | recorded[field]
        found[field] = sorted(value for value in ids if isinstance(value, str) and value)
    return found


def _swept_from(name: str, barns: Collection[str], keep: Mapping[str, Mapping[str, Any]], accounts: Collection[str]):
    """What the sweep takes from collection ``name``: a selector, or None where it takes nothing. It never takes a
    row the keep set (``keep``) names, with the tag or without."""
    if name == SESSIONS and accounts:
        return {TAG_FIELD: {"$ne": True}, "user_id": {"$in": list(accounts)}}
    if name == CORRECTIONS and barns:
        return {TAG_FIELD: {"$ne": True}, "target.resource_type": {"$in": sorted(CORRECTED_TYPES)},
                "target.barn_id": {"$in": list(barns)}}
    if name not in SWEPT or not barns:
        return None
    selector: Dict[str, Any] = {TAG_FIELD: {"$ne": True}, "barn_id": {"$in": list(barns)}}
    if name in keep:
        return {"$and": [selector, {"$nor": [dict(keep[name])]}]}
    return selector


def count_left(database, ids: Optional[Mapping[str, List[str]]] = None, *, barns: Collection[str] = (),
               keep: Optional[Mapping[str, Mapping[str, Any]]] = None,
               accounts: Collection[str] = ()) -> Dict[str, int]:
    """Untagged rows that name a sample barn (``barn_id``) or a sample
    account (``user_id``), by collection (collections with none are left
    out), but the rows of a plan or a comp (``plans_left`` counts those).
    These are rows a running server stored by itself, and the audit trail.
    ``ids`` is ``sample_ids`` as read while the tagged rows were still
    there; without it the ids are read now. With ``barns``, ``keep`` and
    ``accounts`` (what a removal sweeps, see ``teardown``) the rows the
    sweep takes are not counted: what is left is."""
    ids = sample_ids(database) if ids is None else ids
    naming = [{field: {"$in": list(values)}} for field, values in sorted(ids.items()) if values]
    if not naming:
        return {}
    selector = {TAG_FIELD: {"$ne": True}, "$or": naming}
    counts: Dict[str, int] = {}
    for name in _collections(database):
        if name in PLAN_COLLECTIONS:
            continue
        taken = _swept_from(name, barns, keep or {}, accounts)
        found = database[name].count_documents({"$and": [selector, {"$nor": [taken]}]} if taken else selector)
        if found:
            counts[name] = found
    return counts


def _owned_workspace_ids(database, account_ids: List[str]) -> List[str]:
    from core.billing_workspace import is_personal_row

    projection = {"_id": 0, "id": 1, "billing_scope": 1, "account_type": 1}
    rows = database.barns.find({"owner_user_id": {"$in": account_ids}}, projection)
    return [row["id"] for row in rows if isinstance(row.get("id"), str) and row["id"] and is_personal_row(row)]


def plans_left(database, ids: Optional[Mapping[str, List[str]]] = None, *,
               include_workspace_mirrors: bool = False) -> Dict[str, int]:
    """Count untagged plans and comps that name sample barns or accounts, including surviving personal workspace
    mirrors during full teardown. These selectors count rows and are separate from deletion."""
    ids = sample_ids(database) if ids is None else ids
    values = {"barn": list(ids.get("barn_id") or []), "account": list(ids.get("user_id") or [])}
    workspaces = (_owned_workspace_ids(database, values["account"])
                  if include_workspace_mirrors and values["account"] else [])
    counts: Dict[str, int] = {}
    for name, fields in sorted(PLAN_NAMED_BY.items()):
        naming = [{field: {"$in": values[kind]}} for kind, named in sorted(fields.items()) if values[kind]
                  for field in named]
        if workspaces and name in kept.PLAN_ROWS:
            naming.append({kept.PLAN_ROWS[name]: {"$in": workspaces}})
        if not naming:
            continue
        found = database[name].count_documents({TAG_FIELD: {"$ne": True}, "$or": naming})
        if found:
            counts[name] = found
    return counts


def holds(database, barn_id: str) -> Dict[str, int]:
    """The rows a kept barn holds that are not the sample's to keep, by collection: what a run filling it would mix
    with. Every row that names the barn (``barn_id``, or ``account_id`` as a membership and a plan's row do), tagged
    or not, but the rows the keep set names (``kept.keep_set``), tagged or not, and the collections of
    ``NOT_HELD``."""
    keep = kept.keep_set(database)
    naming = {"$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}
    counts: Dict[str, int] = {}
    for name in _collections(database):
        if name in NOT_HELD:
            continue
        selector = {"$and": [naming, {"$nor": [dict(keep[name])]}]} if name in keep else naming
        found = database[name].count_documents(selector)
        if found:
            counts[name] = found
    return counts


def sweep(database, barns: Collection[str], keep: Mapping[str, Mapping[str, Any]], accounts: Collection[str], *,
          dry_run: bool = False) -> Dict[str, int]:
    """Take from the collections of the sweep the untagged rows that name one of ``barns``, but the rows the keep
    set ``keep`` names, and from the sessions those of ``accounts``. Returns how many, by collection."""
    taken: Dict[str, int] = {}
    # The correction records go last, after the rows they correct: one saved before its row went is taken with the
    # rest. A correction saved after its row went corrects nothing: a message's is refused with its update, and a
    # care-task outcome's record goes when its update finds no row (a conflict), unless its process dies first.
    for name in [*sorted({*SWEPT, SESSIONS}), CORRECTIONS]:
        selector = _swept_from(name, barns, keep, accounts)
        if selector is None:
            continue
        found = (database[name].count_documents(selector) if dry_run
                 else database[name].delete_many(selector).deleted_count)
        if found:
            taken[name] = found
    return taken


def _tagged_target_records(database, removing: Callable[[str], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The untagged correction records of the tagged rows of ``TAGGED_TARGETS`` the teardown is about to remove
    (``removing`` gives its selector for a collection), or None when it removes none. A tagged record goes with the
    tagged rows."""
    clauses = []
    for kind, name in sorted(TAGGED_TARGETS.items()):
        ids = sorted({row["id"] for row in database[name].find(removing(name), {"id": 1})
                      if isinstance(row.get("id"), str) and row["id"]})
        if ids:
            clauses.append({"target.resource_type": kind, "target.id": {"$in": ids}})
    return {TAG_FIELD: {"$ne": True}, "$or": clauses} if clauses else None


def teardown(database, *, delete_file: Optional[Callable[[str], Any]] = None,
             dry_run: bool = False, everything: bool = False) -> Dict[str, Any]:
    """Remove every tagged row from ``database`` and every file those rows
    name, but the rows a refresh keeps (``kept.keep_set``), then sweep. With
    ``everything`` the kept rows go too. Returns what was removed and what
    stays: ``{"rows": {collection: count}, "swept": {collection: count},
    "kept": {collection: count}, "files": count, "files_failed": count,
    "left": {collection: count}, "plans": {collection: count}}``. With
    ``dry_run`` nothing is removed and the counts say what would be.

    ``delete_file`` is called with each storage key before the rows go. A file
    that cannot be removed is counted in ``files_failed`` and its row is kept,
    so a later run can find the file again.

    The sweep (``sweep``) runs for every barn the seed made, kept or not. It
    takes the sessions of the accounts removed; a kept barn maker's are left
    to expire. The correction records of the tagged riders and accounts
    among the rows removed go by their ids (``TAGGED_TARGETS``), before those
    rows and again after them, counted with the sweep's.

    ``left`` counts the untagged rows that name a barn or an account of the
    sample's and that this removal does not take (``count_left``), and
    ``plans`` the untagged rows of a plan or a comp that name one
    (``plans_left``). With ``everything`` those point at a barn and an
    account that are gone. The ids, and the counts, are read before anything
    is removed: afterwards no row says which barns and accounts were the
    sample's, and a count that fails then stops a run that has removed
    nothing. The seed's record of its barn makers goes last.

    Before that, a barn the app made for a barn maker and the seed did not
    record is recorded and kept (``kept.recover``; a dry run only counts it
    as kept). Where the app's rows do not agree which barn that is,
    ``kept.Unverified`` is raised and nothing is removed or written. With
    ``everything`` no barn is kept, so there is nothing to find.
    """
    # First, before anything is read for removal: a barn the app made and the seed did not record is recorded (on a
    # dry run only found) and kept, or the refresh stops here where the app's rows do not agree on it.
    makers = None if everything else kept.recover(database, write=not dry_run)
    ids = sample_ids(database)
    keep: Dict[str, Dict[str, Any]] = {} if everything else kept.keep_set(database, makers)
    kept_accounts = [] if everything else kept.kept_accounts(database, makers)
    barns = list(ids["barn_id"])
    accounts = [account for account in ids["user_id"] if account not in set(kept_accounts)]
    left = count_left(database, ids, barns=barns, keep=keep, accounts=accounts)
    plans = plans_left(database, ids, include_workspace_mirrors=everything)
    staying = count_kept(database, keep) if keep else {}
    keys = stored_file_keys(database, keep)
    kept_keys: List[str] = []
    removed_files = 0
    if not dry_run:
        for key in keys:
            if delete_file is None:
                kept_keys.append(key)
                continue
            try:
                delete_file(key)
                removed_files += 1
            except Exception:   # the provider's error may quote a key or host: counted, never printed
                kept_keys.append(key)

    rows: Dict[str, int] = {}

    def removing(name: str) -> Dict[str, Any]:
        selector: Dict[str, Any] = _removed(name, keep)
        if kept_keys:
            selector = {"$and": [selector, {field: {"$nin": kept_keys} for field in STORAGE_KEY_FIELDS}]}
        return selector

    def remove(name: str) -> None:
        selector = removing(name)
        found = (database[name].count_documents(selector) if dry_run
                 else database[name].delete_many(selector).deleted_count)
        if found:
            rows[name] = found

    # The correction records of the tagged riders and accounts about to go (TAGGED_TARGETS), by their ids read now:
    # before those rows, and again after them, for a record a running server saved meanwhile.
    corrected = _tagged_target_records(database, removing)
    taken = 0
    if corrected is not None:
        taken = (database[CORRECTIONS].count_documents(corrected) if dry_run
                 else database[CORRECTIONS].delete_many(corrected).deleted_count)
    for name in _collections(database):
        if name != kept.COLLECTION:
            remove(name)
    if corrected is not None and not dry_run:
        taken += database[CORRECTIONS].delete_many(corrected).deleted_count
    swept = sweep(database, barns, keep, accounts, dry_run=dry_run)
    if taken:
        swept[CORRECTIONS] = swept.get(CORRECTIONS, 0) + taken
    remove(kept.COLLECTION)                        # last: until here it says which barns and accounts were the sample's
    return {"rows": rows, "swept": swept, "kept": staying, "files": len(keys) if dry_run else removed_files,
            "files_failed": len(kept_keys), "left": left, "plans": plans}


def snapshot(database, *, ignore: Iterable[str] = (),
             where: Optional[Mapping[str, Any]] = None) -> Dict[str, List[Mapping[str, Any]]]:
    """Every row of every collection, by collection, sorted by ``_id``. Two
    snapshots are equal exactly when the database holds the same rows. Used by
    the teardown's proof.

    A collection with no rows is left out: a collection the seed was the
    first to write to is empty again after the teardown, and an empty
    collection holds nothing to compare.

    ``where`` narrows the snapshot to the rows it matches (the proof that a
    seed run changed no row it did not make compares the untagged rows)."""
    skipped = set(ignore)
    rows = {
        name: sorted(database[name].find(dict(where or {})), key=lambda row: repr(row.get("_id")))
        for name in _collections(database) if name not in skipped
    }
    return {name: found for name, found in rows.items() if found}
