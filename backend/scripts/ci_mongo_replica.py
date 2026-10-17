"""Initialize only the disposable CI loopback Mongo and prove transactions.

No application import or credentials. A ping alone is not a transactional
readiness check. The smoke database is unique and always cleaned afterward.
"""
import os
import time
from urllib.parse import urlparse
from uuid import uuid4

from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

REPLICA = 'equinesyncCI'


def initialize(uri):
    parsed = urlparse(uri)
    if (parsed.scheme != 'mongodb' or parsed.hostname not in {'localhost', '127.0.0.1'}
            or parsed.username or parsed.password or ',' in parsed.netloc or parsed.query
            or parsed.path not in {'', '/'}):
        raise ValueError('CI Mongo must be a credential-free single loopback endpoint')
    port = parsed.port or 27017
    client = MongoClient(uri, directConnection=True, serverSelectionTimeoutMS=1000)
    deadline = time.monotonic() + 60
    try:
        while True:
            try:
                client.admin.command('ping')
                break
            except PyMongoError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('CI Mongo did not become reachable') from None
                time.sleep(1)
        try:
            client.admin.command('replSetInitiate', {'_id': REPLICA, 'members': [{'_id': 0, 'host': f'localhost:{port}'}]})
        except OperationFailure as exc:
            if exc.code != 23:  # AlreadyInitialized; still verify exact set below.
                raise
        while True:
            hello = client.admin.command('hello')
            if hello.get('setName') == REPLICA and hello.get('isWritablePrimary') is True:
                break
            if hello.get('setName') not in {None, REPLICA}:
                raise RuntimeError('Unexpected CI replica-set identity')
            if time.monotonic() >= deadline:
                raise RuntimeError('CI Mongo never became the expected primary')
            time.sleep(1)
        database = client['es_ci_transaction_smoke_' + uuid4().hex]
        try:
            with client.start_session() as session:
                with session.start_transaction(read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority')):
                    database.probe.insert_one({'_id': 'probe', 'value': 1}, session=session)
                    database.probe.update_one({'_id': 'probe'}, {'$set': {'value': 2}}, session=session)
                    assert database.probe.find_one({'_id': 'probe'}, session=session)['value'] == 2
            assert database.probe.find_one({'_id': 'probe'})['value'] == 2
        finally:
            client.drop_database(database.name)
        print('CI Mongo primary and committed transaction verified.')
    finally:
        client.close()


if __name__ == '__main__':
    initialize(os.environ.get('MONGO_URL', 'mongodb://localhost:27017'))
