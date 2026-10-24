"""Independent wrapper contract: identity is explicit, no retry is synthesized."""
import re
from types import SimpleNamespace
import pytest
from idempotency_test_support import auto_keyed


class Recorder:
    def __init__(self):self.calls=[];self.fail=False
    def __getattr__(self,name):
        def call(*args,**kwargs):
            self.calls.append((name,args,kwargs))
            if self.fail:raise ConnectionError('synthetic whole-answer loss')
            return SimpleNamespace(status_code=200)
        return call


@pytest.mark.parametrize('method',['post','put','patch'])
def test_distinct_unkeyed_operations_get_distinct_valid_keys_without_mutating_headers(method):
    raw=Recorder();client=auto_keyed(raw);headers={'Authorization':'Bearer synthetic'}
    for _ in range(2):getattr(client,method)('/synthetic',headers=headers,json={'same':'payload'})
    keys=[call[2]['headers']['Idempotency-Key'] for call in raw.calls]
    assert keys[0]!=keys[1] and all(re.fullmatch(r'[A-Za-z0-9_-]{6,128}',k) for k in keys)
    assert headers=={'Authorization':'Bearer synthetic'}


@pytest.mark.parametrize('name',['Idempotency-Key','idempotency-key','IDEMPOTENCY-KEY'])
def test_explicit_key_survives_lost_answer_and_deliberate_retry(name):
    raw=Recorder();client=auto_keyed(raw);headers={name:'review-stable-key'}
    raw.fail=True
    with pytest.raises(ConnectionError):client.post('/synthetic',headers=headers)
    assert len(raw.calls)==1  # never automatically resubmit
    raw.fail=False;client.post('/synthetic',headers=headers)
    assert [call[2]['headers'] for call in raw.calls]==[headers,headers]


def test_read_and_generic_request_remain_unwrapped():
    raw=Recorder();client=auto_keyed(raw)
    client.get('/synthetic');client.request('POST','/synthetic')
    assert [call[2] for call in raw.calls]==[{},{}]
