"""Finite synthetic contracts; no app, database, or authority binding is loaded.

The whole access helper runs in a private namespace. Its only domain dependencies
are exact selected ASTs from the real generic/Care helpers. HTTPException,
DuplicateKeyError, barn selection and registration are explicitly synthetic seams;
none supplies authority or native-session qualification. No sys.modules mutation,
global import hook, socket patch, or real notification implementation is used.
"""
import ast
import asyncio
import builtins
import hashlib
import inspect
import json
from pathlib import Path
import sys
import types
import typing
import unittest
from contextvars import ContextVar


CORE = Path(__file__).resolve().parents[1] / 'core'



def clone_fixture(value):
    """Copy only this suite's synthetic containers; no optional module imports."""
    if isinstance(value, dict):
        return {key: clone_fixture(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clone_fixture(item) for item in value]
    if isinstance(value, tuple):
        return tuple(clone_fixture(item) for item in value)
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise AssertionError('Unexpected synthetic fixture value')


class SyntheticHTTPException(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SyntheticDuplicateKeyError(Exception):
    pass


class UnknownWrite(Exception):
    pass


def selected_functions(path, names, namespace):
    """Compile only the listed real definitions; imports in this slice are closed."""
    parsed = ast.parse(path.read_text(), filename=str(path))
    nodes = [node for node in parsed.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name in names]
    if {node.name for node in nodes} != set(names) or len(nodes) != len(names):
        raise AssertionError('Exact dependency function inventory changed')
    if any(isinstance(node, (ast.Import, ast.ImportFrom))
           for definition in nodes for node in ast.walk(definition)):
        raise AssertionError('Selected dependency acquired an unreviewed import')
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)


def load_private():
    def synthetic_barn(user):
        # A fixture identity selector, never a current-authority decision.
        if set(user) != {'id', 'barn_id'} or not user['barn_id'].startswith('fixture-'):
            raise AssertionError('Only explicit synthetic principals are accepted')
        return user['barn_id']

    generic = {'json': json, 'hashlib': hashlib, 'resolve_barn_id': synthetic_barn}
    selected_functions(CORE / 'editor_commands.py',
                       {'version', 'identity', 'validate_projection'}, generic)
    care = {'_guard': ContextVar('synthetic_care_guard', default=None),
            'HTTPException': SyntheticHTTPException,
            'DuplicateKeyError': SyntheticDuplicateKeyError}
    selected_functions(CORE / 'care_editor_commands.py',
                       {'identity_value', 'snapshot_filter', 'guarded_source', 'update_one'}, care)
    captures = []
    notices = []
    care['register_source'] = lambda *args: None
    care['register'] = lambda *args, **kwargs: captures.append((args, kwargs))
    ce = types.SimpleNamespace(**care)
    modules = {
        ('typing', ('get_type_hints', 'get_origin'), 0): typing,
        ('contextvars', ('ContextVar',), 0): types.SimpleNamespace(ContextVar=ContextVar),
        ('core.editor_commands', ('identity', 'validate_projection'), 0): types.SimpleNamespace(**generic),
        ('fastapi', ('HTTPException',), 0): types.SimpleNamespace(HTTPException=SyntheticHTTPException),
        ('core', ('care_editor_commands',), 0): types.SimpleNamespace(care_editor_commands=ce),
        ('inspect', (), 0): inspect,
        ('core.access_notification_repair', ('register',), 0):
            types.SimpleNamespace(register=lambda *args: notices.append(args)),
    }

    def closed_import(name, globals=None, locals=None, fromlist=(), level=0):
        key = (name, tuple(fromlist or ()), level)
        if key not in modules:
            raise AssertionError('Unreviewed private import: ' + repr(key))
        return modules[key]

    namespace = {'__name__': '_private_access_session_subject',
                 '__builtins__': {**vars(builtins), '__import__': closed_import}}
    path = CORE / 'access_editor_commands.py'
    exec(compile(path.read_text(), str(path), 'exec'), namespace)
    return types.SimpleNamespace(**namespace), ce, generic, captures, notices, closed_import


class Store:
    def __init__(self, row):
        self.row = clone_fixture(row)
        self.calls = []
        self.matched = 1
        self.read_error = self.write_error = self.insert_error = None

    async def find_one(self, query, **kwargs):
        self.calls.append(('find', clone_fixture(query), dict(kwargs)))
        if self.read_error is not None:
            raise self.read_error
        return clone_fixture(self.row)

    async def update_one(self, query, updates, **kwargs):
        self.calls.append(('update', clone_fixture(query), clone_fixture(updates), dict(kwargs)))
        if self.write_error is not None:
            raise self.write_error
        return types.SimpleNamespace(matched_count=self.matched)

    async def insert_one(self, row, **kwargs):
        self.calls.append(('insert', clone_fixture(row), dict(kwargs)))
        if self.insert_error is not None:
            raise self.insert_error
        return types.SimpleNamespace(inserted_id='fixture-stored')

    async def create_index(self, keys, **kwargs):
        self.calls.append(('index', clone_fixture(keys), dict(kwargs)))


class DB:
    def __init__(self, store, flag=False):
        self.store = store
        self._student_contact_transaction = flag

    def __getitem__(self, name):
        if name != 'delegations':
            raise AssertionError('Unexpected synthetic collection: ' + name)
        return self.store


class AccessSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.subject, self.ce, self.generic, self.captures, self.notices, self.importer = load_private()
        self.row = {'_id': 'fixture-physical', 'id': 'grant-1', 'status': 'active', 'grantee_user_id': 'recipient-1'}
        self.store = Store(self.row)
        self.db = DB(self.store)
        self.session = object()
        self.query = {'id': 'grant-1'}
        self.updates = {'$set': {'status': 'revoked'}}
        self.user = {'id': 'actor-1', 'barn_id': 'fixture-barn'}
        self.claim = self.generic['identity'](self.user, 'care_editor_access_delegation', 'revoke', 'request-1')

    def baseline(self, row=None):
        data = clone_fixture(self.row if row is None else row)
        rows = {('delegations', 'grant-1'): data}
        self.ce._guard.set({'rows': rows})
        return rows

    async def mutate(self, **kwargs):
        return await self.subject.update_one(self.db, 'delegations', self.query, self.updates, **kwargs)

    def assert_sessions(self):
        self.assertEqual([c[0] for c in self.store.calls], ['find', 'update'])
        self.assertIs(self.store.calls[0][-1]['session'], self.session)
        self.assertIs(self.store.calls[1][-1]['session'], self.session)
        self.assertEqual(self.store.calls[0][-1], {'session': self.session})

    def registered_execute(self, callback):
        namespace = {'create_delegation': callback, 'revoke_delegation': callback}
        self.subject.register(object(), self.db, object(), 'delegations', namespace)
        self.assertEqual(len(self.captures), 2)
        self.assertEqual(len(self.notices), 2)  # capture only; no notices executed
        return self.captures[1][0][5]

    async def invoke_registered(self, callback):
        execute = self.registered_execute(callback)
        return await execute({'delegation_id': 'grant-1'}, object(), self.user,
                             {'subject_id': 'fixture-subject'}, 'baseline-1', 'request-1')

    async def test_ae_s01_legacy_insert_omitted_has_no_session_and_returns_none(self):
        result = await self.subject.final_insert(self.db, 'delegations', self.row)
        self.assertIsNone(result)
        self.assertEqual(self.store.calls, [('insert', self.row, {})])

    async def test_ae_s01_legacy_insert_none_omits_store_keyword(self):
        await self.subject.final_insert(self.db, 'delegations', self.row, session=None)
        self.assertEqual(self.store.calls[0][-1], {})

    async def test_ae_s01_unguarded_omitted_is_direct_write(self):
        result = await self.mutate(comment='fixture')
        self.assertEqual(result.matched_count, 1)
        self.assertEqual(self.store.calls, [('update', self.query, self.updates, {'comment': 'fixture'})])

    async def test_ae_s01_unguarded_explicit_none_is_forwarded(self):
        await self.mutate(session=None)
        self.assertEqual(self.store.calls[0][-1], {'session': None})

    async def test_ae_s01_guarded_omitted_keeps_legacy_consumption(self):
        rows = self.baseline()
        await self.mutate()
        self.assertEqual(rows, {})
        self.assertEqual(self.store.calls[0][-1], {})
        self.assertEqual(self.store.calls[-1][-1], {'upsert': False})

    async def test_ae_s01_guarded_none_keeps_existing_keyword_error(self):
        rows = self.baseline()
        with self.assertRaisesRegex(TypeError, 'session'):
            await self.mutate(session=None)
        self.assertEqual(self.store.calls, [])
        self.assertIn(('delegations', 'grant-1'), rows)

    async def test_ae_s01_transaction_flag_omitted_retains_baseline(self):
        self.db._student_contact_transaction = True
        rows = self.baseline()
        await self.mutate()
        self.assertIn(('delegations', 'grant-1'), rows)
        self.assertEqual(self.store.calls[0][-1], {})
        self.assertEqual(self.store.calls[-1][-1], {})

    async def test_ae_s01_transaction_flag_none_keeps_read_write_asymmetry(self):
        self.db._student_contact_transaction = True
        self.baseline()
        await self.mutate(session=None)
        self.assertEqual(self.store.calls[0][-1], {})
        self.assertEqual(self.store.calls[-1][-1], {'session': None})

    async def test_ae_s01_legacy_missing_row_upsert_retains_index_path(self):
        self.store.row = None
        self.ce._guard.set({'rows': {}})
        await self.mutate(upsert=True)
        self.assertEqual([c[0] for c in self.store.calls], ['find', 'index', 'update'])
        self.assertEqual(self.store.calls[-1][-1], {'upsert': True})

    async def test_ae_s01_legacy_stale_source_keeps_conflict(self):
        self.db._student_contact_transaction = True
        self.baseline()
        self.store.row['status'] = 'changed'
        with self.assertRaises(SyntheticHTTPException) as error:
            await self.mutate()
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual([c[0] for c in self.store.calls], ['find'])

    async def test_ae_s02_insert_uses_exact_session_and_original_proof(self):
        self.subject.CURRENT.set(self.claim)
        original = clone_fixture(self.row)
        result = await self.subject.final_insert(self.db, 'delegations', self.row, session=self.session)
        call = self.store.calls[0]
        self.assertIsNone(result)
        self.assertIs(call[-1]['session'], self.session)
        self.assertEqual(call[1]['access_command_proofs'], {self.claim['_id']: {'result': {'ok': True, 'id': 'grant-1', 'status': 'active'}}})
        self.assertEqual(self.row, original)

    async def test_ae_s02_insert_without_current_does_not_mint_proof(self):
        await self.subject.final_insert(self.db, 'delegations', self.row, session=self.session)
        self.assertNotIn('access_command_proofs', self.store.calls[0][1])

    async def test_ae_s02_distinct_original_claims_keep_distinct_markers(self):
        ids = []
        for request in ('first', 'second'):
            claim = self.generic['identity'](self.user, 'care_editor_access_delegation', 'grant', request)
            self.subject.CURRENT.set(claim)
            ids.append(claim['_id'])
            await self.subject.final_insert(self.db, 'delegations', self.row, session=self.session)
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual([list(c[1]['access_command_proofs']) for c in self.store.calls], [[ids[0]], [ids[1]]])

    async def test_ae_s02_update_proof_and_filter_preserve_original_claim(self):
        self.subject.CURRENT.set(self.claim)
        await self.mutate(session=self.session, final_result={'id': 'grant-1', 'status': 'revoked', 'secret': 'omitted'})
        write = self.store.calls[-1]
        key = 'access_command_proofs.' + self.claim['_id']
        self.assertEqual(write[2]['$set'][key], {'result': {'ok': True, 'id': 'grant-1', 'status': 'revoked'}})
        self.assertEqual(write[2]['$set']['status'], 'revoked')
        self.assertEqual(write[1]['$and'][1]['access_command_proofs'], {'$exists': False})
        self.assertNotIn('_id', write[1]['$and'][1])  # unchanged snapshot_filter convention
        self.assertEqual(self.updates, {'$set': {'status': 'revoked'}})

    async def test_ae_s02_projection_rejects_oversized_ack_before_io(self):
        self.subject.CURRENT.set(self.claim)
        with self.assertRaises(ValueError):
            await self.mutate(session=self.session, final_result={'id': 'x' * 16385})
        self.assertEqual(self.store.calls, [])

    async def test_ae_s03_unguarded_non_none_binds_read_and_write(self):
        await self.mutate(session=self.session)
        self.assert_sessions()

    async def test_ae_s03_guarded_non_none_bypasses_incompatible_delegate(self):
        self.baseline()
        async def forbidden(*args, **kwargs):
            raise AssertionError('Legacy delegate must not run')
        self.ce.update_one = forbidden
        await self.mutate(session=self.session)
        self.assert_sessions()

    async def test_ae_s03_transaction_flag_non_none_is_explicit_same_session(self):
        self.db._student_contact_transaction = True
        self.baseline()
        await self.mutate(session=self.session)
        self.assert_sessions()

    async def test_ae_s03_write_kwargs_stay_off_preread(self):
        await self.mutate(session=self.session, comment='fixture', array_filters=[{'item.id': 'fixture'}], upsert=False)
        self.assert_sessions()
        self.assertEqual(self.store.calls[-1][-1], {'session': self.session, 'comment': 'fixture', 'array_filters': [{'item.id': 'fixture'}], 'upsert': False})

    async def test_ae_s03_falsey_non_none_session_is_not_treated_as_legacy(self):
        self.session = 0  # propagation test only, not native-session admission
        await self.mutate(session=self.session)
        self.assert_sessions()

    async def test_ae_s04_missing_existing_row_fails_before_write(self):
        self.store.row = None
        with self.assertRaises(SyntheticHTTPException) as error:
            await self.mutate(session=self.session)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual([c[0] for c in self.store.calls], ['find'])

    async def test_ae_s04_changed_reviewed_row_fails_before_write(self):
        self.baseline()
        self.store.row['status'] = 'changed'
        with self.assertRaises(SyntheticHTTPException) as error:
            await self.mutate(session=self.session)
        self.assertEqual(error.exception.detail['code'], 'care_source_conflict')
        self.assertEqual([c[0] for c in self.store.calls], ['find'])

    async def test_ae_s04_reviewed_absence_rejects_new_row(self):
        self.ce._guard.set({'rows': {('delegations', 'grant-1'): None}})
        with self.assertRaises(SyntheticHTTPException):
            await self.mutate(session=self.session)
        self.assertEqual(len(self.store.calls), 1)

    async def test_ae_s04_zero_match_is_conflict_not_success(self):
        self.store.matched = 0
        with self.assertRaises(SyntheticHTTPException) as error:
            await self.mutate(session=self.session)
        self.assertEqual(error.exception.status_code, 409)
        self.assert_sessions()

    async def test_ae_s04_multiple_matches_are_not_accepted(self):
        self.store.matched = 2
        with self.assertRaises(SyntheticHTTPException):
            await self.mutate(session=self.session)
        self.assert_sessions()

    async def test_ae_s05_repeated_callback_keeps_matching_reviewed_baseline(self):
        rows = self.baseline()
        original = clone_fixture(rows)
        await self.mutate(session=self.session)
        await self.mutate(session=self.session)
        self.assertEqual(rows, original)
        self.assertEqual(self.store.calls[1][1], self.store.calls[3][1])
        self.assertEqual(len(self.store.calls), 4)

    async def test_ae_s05_changed_source_on_retry_retains_conflict_and_baseline(self):
        rows = self.baseline()
        original = clone_fixture(rows)
        await self.mutate(session=self.session)
        self.store.row['status'] = 'changed'
        with self.assertRaises(SyntheticHTTPException):
            await self.mutate(session=self.session)
        self.assertEqual(rows, original)
        self.assertEqual([c[0] for c in self.store.calls], ['find', 'update', 'find'])

    async def test_ae_s05_missing_guard_entry_uses_current_row_without_creating_entry(self):
        rows = {('delegations', 'other'): {'id': 'other'}}
        self.ce._guard.set({'rows': rows})
        original = clone_fixture(rows)
        await self.mutate(session=self.session)
        self.assertEqual(rows, original)
        self.assertEqual(self.store.calls[-1][1]['$and'][1]['status'], 'active')

    async def test_ae_s05_absent_guard_is_only_current_row_cas(self):
        self.store.row['new_field'] = None
        await self.mutate(session=self.session)
        self.assertIsNone(self.ce._guard.get())
        self.assertIsNone(self.store.calls[-1][1]['$and'][1]['new_field'])

    async def test_ae_s05_absent_update_field_gets_absence_predicate(self):
        self.updates = {'$set': {'new_field': 'new-value'}}
        await self.mutate(session=self.session)
        self.assertEqual(self.store.calls[-1][1]['$and'][1]['new_field'], {'$exists': False})

    async def test_ae_s06_upsert_true_rejected_before_any_storage(self):
        with self.assertRaises(SyntheticHTTPException) as error:
            await self.mutate(session=self.session, upsert=True)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.store.calls, [])

    async def test_ae_s06_upsert_non_boolean_rejected_before_storage(self):
        with self.assertRaises(SyntheticHTTPException):
            await self.mutate(session=self.session, upsert='false')
        self.assertEqual(self.store.calls, [])

    async def test_ae_s06_upsert_none_rejected_before_storage(self):
        with self.assertRaises(SyntheticHTTPException):
            await self.mutate(session=self.session, upsert=None)
        self.assertEqual(self.store.calls, [])

    async def test_ae_s06_upsert_false_permits_existing_row_without_index(self):
        await self.mutate(session=self.session, upsert=False)
        self.assert_sessions()
        self.assertFalse(self.store.calls[-1][-1]['upsert'])

    async def test_ae_s07_read_error_propagates_without_write_or_retry(self):
        failure = RuntimeError('fixture read failed')
        self.store.read_error = failure
        with self.assertRaises(RuntimeError) as error:
            await self.mutate(session=self.session)
        self.assertIs(error.exception, failure)
        self.assertEqual([c[0] for c in self.store.calls], ['find'])

    async def test_ae_s07_update_unknown_propagates_without_replay(self):
        failure = UnknownWrite('fixture outcome unknown')
        self.store.write_error = failure
        with self.assertRaises(UnknownWrite) as error:
            await self.mutate(session=self.session)
        self.assertIs(error.exception, failure)
        self.assert_sessions()

    async def test_ae_s07_insert_unknown_propagates_without_replay(self):
        failure = UnknownWrite('fixture insert outcome unknown')
        self.store.insert_error = failure
        with self.assertRaises(UnknownWrite) as error:
            await self.subject.final_insert(self.db, 'delegations', self.row, session=self.session)
        self.assertIs(error.exception, failure)
        self.assertEqual([c[0] for c in self.store.calls], ['insert'])

    async def test_ae_s07_update_cancellation_propagates(self):
        self.store.write_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.mutate(session=self.session)
        self.assert_sessions()

    async def test_ae_s07_insert_cancellation_propagates(self):
        self.store.insert_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.subject.final_insert(self.db, 'delegations', self.row, session=self.session)
        self.assertEqual(len(self.store.calls), 1)

    async def test_ae_s07_registered_success_restores_outer_current(self):
        outer = {'_id': 'outer-fixture'}
        self.subject.CURRENT.set(outer)
        async def callback(user, delegation_id):
            self.assertEqual(self.subject.CURRENT.get(), self.claim)
            await self.mutate(session=self.session, final_result={'id': delegation_id, 'status': 'revoked'})
            return 'fixture callback return, not committed success'
        result = await self.invoke_registered(callback)
        self.assertEqual(result, 'fixture callback return, not committed success')
        self.assertIs(self.subject.CURRENT.get(), outer)
        self.assertIn('access_command_proofs.' + self.claim['_id'], self.store.calls[-1][2]['$set'])

    async def test_ae_s07_registered_error_resets_current(self):
        failure = RuntimeError('fixture callback failed')
        async def callback(user, delegation_id):
            self.assertEqual(self.subject.CURRENT.get(), self.claim)
            raise failure
        with self.assertRaises(RuntimeError) as error:
            await self.invoke_registered(callback)
        self.assertIs(error.exception, failure)
        self.assertIsNone(self.subject.CURRENT.get())

    async def test_ae_s07_registered_cancellation_resets_current(self):
        async def callback(user, delegation_id):
            self.assertEqual(self.subject.CURRENT.get(), self.claim)
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.invoke_registered(callback)
        self.assertIsNone(self.subject.CURRENT.get())

    async def test_ae_s07_registered_unknown_keeps_original_marker_and_resets(self):
        self.store.write_error = UnknownWrite('fixture pending outcome')
        async def callback(user, delegation_id):
            await self.mutate(session=self.session, final_result={'id': delegation_id})
        with self.assertRaises(UnknownWrite):
            await self.invoke_registered(callback)
        self.assertIsNone(self.subject.CURRENT.get())
        self.assertEqual(len(self.store.calls), 2)
        self.assertIn('access_command_proofs.' + self.claim['_id'], self.store.calls[-1][2]['$set'])

    async def test_ae_s07_registered_failure_then_new_attempt_has_distinct_identity(self):
        seen = []
        async def callback(user, delegation_id):
            seen.append(self.subject.CURRENT.get()['_id'])
            raise UnknownWrite('fixture unknown')
        execute = self.registered_execute(callback)
        for request in ('fixture-attempt-a', 'fixture-attempt-b'):
            with self.assertRaises(UnknownWrite):
                await execute({'delegation_id': 'grant-1'}, object(), self.user, {}, 'base', request)
            self.assertIsNone(self.subject.CURRENT.get())
        self.assertNotEqual(seen[0], seen[1])
        # This checks isolation only; it does not authorize retry with a new key.

    async def test_ae_s07_private_importer_refuses_client_and_unlisted_modules(self):
        for name in ('pymongo', 'motor', 'socket', 'core.auth', 'core.access_notification_repair'):
            with self.assertRaisesRegex(AssertionError, 'Unreviewed private import'):
                self.importer(name)

    async def test_ae_s07_private_load_keeps_native_module_and_import_identities(self):
        before = {name: sys.modules.get(name) for name in ('core', 'core.editor_commands', 'core.care_editor_commands', 'fastapi')}
        importer = builtins.__import__
        load_private()
        self.assertIs(builtins.__import__, importer)
        self.assertEqual({name: sys.modules.get(name) for name in before}, before)


if __name__ == '__main__':
    unittest.main(verbosity=2)
