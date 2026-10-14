"""Serialize program authority changes with exact accepted-term issuance.

A command is claimed on the program document. Unknown effects keep the lock;
there is no timer that silently replays a financial command.
"""
from contextlib import asynccontextmanager
from uuid import uuid4
from fastapi import HTTPException
from core import trainer_billing_authority as tba
from core.tenancy import barn_filter


@asynccontextmanager
async def authority_lock(db, user, program_id, *, action, request_id=None):
    prog = await tba.program(db, user, program_id)
    if prog.get('authority_command'):
        raise HTTPException(409, 'A program change needs confirmation before another financial or authority action')
    from core.finance_editor_commands import CURRENT_COMMAND
    proof = CURRENT_COMMAND.get() or {}
    request_id = request_id or proof.get('request_id')
    key = str(uuid4())
    scope = barn_filter(user, {'id': program_id, 'status': 'active', 'version': prog['version'],
        'authority_command': prog['authority_command'] if 'authority_command' in prog else {'$exists': False}})
    changed = await db[tba.PROGRAMS].update_one(scope, {'$set': {'authority_command': {'id': key, 'actor_id': user['id'], 'action': action, 'request_id': request_id, 'editor_adapter': proof.get('adapter'), 'editor_action': proof.get('action'), 'started_at': tba.now()}}})
    if changed.matched_count != 1:
        raise HTTPException(409, 'Program authority changed; review it before proceeding')
    try:
        yield key
    except HTTPException:
        # Domain HTTP rejections have no pending financial effect. Financial
        # effect writers represent ambiguous effects with an explicit result.
        await db[tba.PROGRAMS].update_one({'id': program_id, 'authority_command.id': key}, {'$set': {'authority_command': None}})
        raise
    except Exception:
        raise
    else:
        await db[tba.PROGRAMS].update_one({'id': program_id, 'authority_command.id': key}, {'$set': {'authority_command': None}})


async def release_proven(db, user, program_id, request_id, *, editor_action=None, editor_adapter="trainer_financial_operations"):
    """Clear only the exact command after a durable domain result is established.

    This never replays notices, payments, or an unknown financial effect.
    """
    query = barn_filter(user, {'id': program_id, 'authority_command.actor_id': user['id'],
        'authority_command.request_id': request_id})
    if editor_action:
        query.update({'authority_command.editor_adapter': editor_adapter,
                      'authority_command.editor_action': editor_action})
    await db[tba.PROGRAMS].update_one(query, {'$set': {'authority_command': None}})


@asynccontextmanager
async def invoice_authority_lock(db, user, invoice, *, action, request_id):
    if tba.program_bound(invoice):
        async with authority_lock(db, user, invoice['trainer_program_id'], action=action, request_id=request_id):
            yield
    else:
        yield
