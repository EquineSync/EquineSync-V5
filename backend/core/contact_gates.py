"""FF-28-R008 PR 2: the shared participant gate (interface stub for the red run)."""
COLLECTION = "contact_gates"
INDEX_NAME = "contact_gates_barn_user_once"


class GateUnavailable(RuntimeError):
    pass


async def touch(db, barn_id, user_ids, *, session):
    raise NotImplementedError
