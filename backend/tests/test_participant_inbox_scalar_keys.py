"""Independent malformed legacy array keys must not manufacture unusable cursors."""
import pytest
from test_participant_inbox_reads import seed,row,headers,list_body

@pytest.mark.parametrize('field',['id','created_at'])
def test_array_containing_string_is_not_a_string_pagination_key(client,isolated_app_database,field):
    db=seed(isolated_app_database)
    invalid=[]
    for n in range(100):
        value=row(f'held-array-{n:03}','owner',created_at='z'*128)
        value[field]=[value[field]]
        invalid.append(value)
    db.messages.insert_many(invalid)
    first=list_body(client)
    assert first['state']=='loaded',repr({'state':first['state'],'count':len(first['items']),'cursor_length':len(first['next_cursor'] or '')})
    assert [x['conversation_id'] for x in first['items']]==['incoming-owner']
    assert first['next_cursor'] is None
    assert db.messages.count_documents({})==103


@pytest.mark.parametrize('field',['id','created_at'])
def test_empty_scalar_keys_remain_ineligible_without_hiding_valid_record(client,isolated_app_database,field):
    db=seed(isolated_app_database)
    value=row('held-empty','owner')
    value[field]=''
    db.messages.insert_one(value)
    body=list_body(client)
    assert [item['conversation_id'] for item in body['items']]==['incoming-owner']
    assert body['next_cursor'] is None
    assert db.messages.count_documents({})==4


@pytest.mark.parametrize('whitespace',[' ', '\t', '\u2003'])
def test_nonempty_whitespace_keys_keep_existing_ordinary_eligibility_and_page(client,isolated_app_database,whitespace):
    db=seed(isolated_app_database)
    db.messages.delete_many({})
    identities=[whitespace*255+ending for ending in ['X','Y']]
    db.messages.insert_many([row(identity,'owner',created_at=whitespace*128) for identity in identities])
    first=list_body(client,limit=1)
    assert len(first['items'])==1 and first['next_cursor']
    assert len(first['next_cursor'])<=4096
    second=list_body(client,limit=1,cursor=first['next_cursor'])
    assert len(second['items'])==1 and second['next_cursor'] is None
    assert {first['items'][0]['conversation_id'],second['items'][0]['conversation_id']}==set(identities)
    assert db.messages.count_documents({})==2
