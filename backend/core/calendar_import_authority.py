"""Current actors and targets in the active barn for calendar reads and writes."""
import secrets

from fastapi import HTTPException

from core.barn_members import PERSON_PROJECTION, SCHEDULE_TRAINER_ROLES, first_rows, person_is_current, placed_at
from core.barn_scope import role_of
from core.tenancy import resolve_barn_id


IMPORTING_MANAGEMENT = frozenset({"admin", "barn_manager"})   # hold training:write, as trainers do


class ImportAuthorityChanged(HTTPException):
    """An authority refusal stops the whole import, including remaining rows."""


async def current_people(db, barn_id, ids, session=None, *, include_names=False):
    """Same current-account and first active membership rules as barn_members, inside a row's transaction too."""
    people = {}
    guests = {}
    ids = sorted({uid for uid in ids if isinstance(uid, str) and uid})
    projection = {**PERSON_PROJECTION, "full_name": 1} if include_names else PERSON_PROJECTION
    rows = await db.users.find({"id": {"$in": ids}}, projection,
                               session=session).sort("_id", 1).to_list(None)
    seen = set()
    for row in rows:
        uid = row["id"]
        if uid in seen:
            continue
        seen.add(uid)
        if not person_is_current(row):
            continue
        if resolve_barn_id(row) == barn_id:
            people[uid] = row
        else:
            guests[uid] = row
    if guests:
        for uid, membership in (await first_rows(db, barn_id, guests, session=session)).items():
            if membership.get("role"):
                people[uid] = {**guests[uid], "role": membership["role"]}
    return people


def actor_role(user, people):
    """Use the authenticated role only while the actor still holds it in this barn."""
    role = role_of(user)
    if person_is_current(user) and role and people.get(user["id"], {}).get("role") == role:
        return role
    return None


async def require_importer(db, user, trainer_user_id, *, session=None):
    """Resolve the file or link actor and target before reading participants or committing a row."""
    barn_id = resolve_barn_id(user)
    actor = user.get("id")
    people = await current_people(db, barn_id, [actor, trainer_user_id], session)
    role = actor_role(user, people)
    if role == "trainer":
        if trainer_user_id not in (None, "", actor):
            raise ImportAuthorityChanged(403, "A trainer imports only their own calendar.")
        trainer_user_id = actor
    elif role not in IMPORTING_MANAGEMENT:
        raise ImportAuthorityChanged(403, "Only trainers and barn managers can import a calendar.")
    elif not isinstance(trainer_user_id, str) or not trainer_user_id:
        raise ImportAuthorityChanged(422, "Choose whose calendar this is: a trainer at this barn.")
    elif people.get(trainer_user_id, {}).get("role") not in SCHEDULE_TRAINER_ROLES:
        raise ImportAuthorityChanged(422, "Choose a current trainer at this barn.")
    if session is not None:
        await guard_schedule_write(db, barn_id, people, trainer_user_id, session)
    return barn_id, trainer_user_id


async def guard_schedule_write(db, barn_id, people, trainer_id, session):
    """Keep the schedule writer's trainer qualification and both people's authority through commit."""
    if session is None or not session.in_transaction:
        raise RuntimeError("Calendar authority requires the schedule row transaction.")
    if people.get(trainer_id, {}).get("role") not in SCHEDULE_TRAINER_ROLES:
        raise ImportAuthorityChanged(422, "Choose a current trainer at this barn.")
    await guard_people(db, barn_id, people, session)


async def guard_people(db, barn_id, people, session, *, include_ids=()):
    """Serialize changes to the named users and their deciding memberships through commit."""
    if session is None or not session.in_transaction:
        raise RuntimeError("Calendar authority requires a transaction.")
    ids = sorted(people.keys() | set(include_ids))
    touch = {"$set": {"_calendar_link_write_guard": secrets.token_hex(12)}}
    await _lock_authority(db.users, {"id": {"$in": ids}}, touch, session)
    # A suspended person or ended visit can be absent from current_people. Guard their
    # user and existing facility memberships too, so reinstatement conflicts with retirement.
    guests = [uid for uid in ids if uid not in people or resolve_barn_id(people[uid]) != barn_id]
    if guests:
        # Reactivating an earlier membership can change which role applies.
        await _lock_authority(db.account_memberships, {"user_id": {"$in": guests}, "account_type": "facility",
                                                       **placed_at(barn_id)}, touch, session)


async def _lock_authority(collection, query, touch, session):
    # Mongo holds a write lock through transaction end. Remove the temporary marker in the same transaction
    # so ordinary account and membership records never reveal a calendar import.
    await collection.update_many(query, touch, session=session)
    await collection.update_many({**query, **touch["$set"]}, {"$unset": {"_calendar_link_write_guard": ""}},
                                 session=session)
