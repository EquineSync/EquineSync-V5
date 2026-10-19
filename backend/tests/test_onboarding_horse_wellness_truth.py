"""Normal JWT + actual Mongo: creation/import cannot invent a wellness score.

Finite CSV int(float) conversion remains compatible. This is data truthfulness,
not a clinical algorithm, new range rule or historical correction.
"""
import pytest
from core.auth import create_token

BARN = 'wellness-intake-barn'

def prepare(db):
    db.barns.insert_one({'id':BARN,'status':'active'})
    for uid,role in [('intake-manager','barn_manager'),('intake-owner','horse_owner')]:
        db.users.insert_one({'id':uid,'barn_id':BARN,'role':role,'full_name':uid,
            'account_status':'active','role_status':'active','minor_status':'adult'})
        db.account_memberships.insert_one({'id':'member-'+uid,'user_id':uid,'barn_id':BARN,
            'account_type':'facility','account_id':BARN,'role':role,
            'membership_status':'active','role_status':'active'})

def headers(uid='intake-manager',role='barn_manager',barn=BARN):
    return {'Authorization':'Bearer '+create_token(uid,role,barn),'X-Active-Barn':barn}

@pytest.mark.parametrize('fields,expected',[
    ({},None),({'wellness_score':None},None),({'wellness_score':0},0),
    ({'wellness_score':85},85),({'wellness_score':'92'},92),
])
def test_normal_horse_creation_preserves_unknown_and_recorded_values(client,isolated_app_database,fields,expected):
    db=isolated_app_database;prepare(db)
    response=client.post('/api/horses',headers=headers(),json={
        'name':'Direct intake horse','owner_id':'intake-owner',**fields})
    assert response.status_code==200,response.text
    row=response.json();assert row['wellness_score']==expected
    assert db.horses.find_one({'id':row['id']})['wellness_score']==expected
    assert client.get('/api/horses/'+row['id'],headers=headers()).json()['wellness_score']==expected
    assert client.get('/api/horses/'+row['id'],headers=headers('intake-owner','horse_owner')).json()['wellness_score']==expected

@pytest.mark.parametrize('value',['','bad','NaN','Infinity','-Infinity',92.5])
def test_direct_invalid_values_keep_existing_integer_schema_validation(client,isolated_app_database,value):
    db=isolated_app_database;prepare(db)
    response=client.post('/api/horses',headers=headers(),json={
        'name':'Invalid direct horse','owner_id':'intake-owner','wellness_score':value})
    assert response.status_code==422,response.text
    assert db.horses.count_documents({})==0

@pytest.mark.parametrize('fields,expected',[
    ({},None),({'wellness_score':None},None),({'wellness_score':''},None),
    ({'wellness_score':'  '},None),({'wellness_score':0},0),({'wellness_score':'0'},0),
    ({'wellness_score':'85'},85),({'wellness_score':'92.5'},92),
])
def test_reviewed_typed_csv_rows_preserve_unknown_zero_and_existing_finite_conversion(client,isolated_app_database,fields,expected):
    db=isolated_app_database;prepare(db)
    # CSV preview normalizes missing/null/blank alike. Commit also normalizes
    # the typed reviewed rows; no AI extractor or provider participates.
    raw={'name':'CSV intake horse',**fields}
    text='name'+(',wellness_score' if 'wellness_score' in fields else '')+'\nCSV intake horse'
    if 'wellness_score' in fields:text+=','+str(fields['wellness_score'] if fields['wellness_score'] is not None else '')
    preview=client.post('/api/onboarding/csv-preview',headers=headers(),json={'kind':'horses','csv_text':text+'\n'})
    assert preview.status_code==200,preview.text
    assert preview.json()['row_reviews'][0]['status']=='ready'
    assert db.horses.count_documents({})==0
    saved=client.post('/api/onboarding/csv-commit',headers=headers(),json={'kind':'horses','rows':[raw],'reviewed':True})
    assert saved.status_code==200,saved.text
    assert saved.json()['created']==1 and saved.json()['errors']==0
    row=db.horses.find_one({'name':'CSV intake horse'})
    assert row['wellness_score']==expected
    assert client.get('/api/horses/'+row['id'],headers=headers()).json()['wellness_score']==expected
    replay=client.post('/api/onboarding/csv-commit',headers=headers(),json={'kind':'horses','rows':[raw],'reviewed':True})
    assert replay.status_code==200 and replay.json()['batch_id']==saved.json()['batch_id']
    assert db.horses.count_documents({})==1

@pytest.mark.parametrize('value',['bad','NaN','Infinity','-Infinity','1e309'])
def test_invalid_csv_score_is_itemized_error_and_never_written(client,isolated_app_database,value):
    db=isolated_app_database;prepare(db)
    preview=client.post('/api/onboarding/csv-preview',headers=headers(),json={
        'kind':'horses','csv_text':'name,wellness_score\nInvalid score horse,'+value+'\n'})
    assert preview.status_code==200,preview.text
    body=preview.json();assert body['row_reviews'][0]['status']=='error'
    assert 'wellness' in ' '.join(body['row_reviews'][0]['messages']).lower()
    assert body['commit_allowed'] is False and db.horses.count_documents({})==0
    # A caller skipping the UI review is still revalidated server-side.
    saved=client.post('/api/onboarding/csv-commit',headers=headers(),json={
        'kind':'horses','rows':body['rows'],'reviewed':True})
    assert saved.status_code==200,saved.text
    assert saved.json()['created']==0 and saved.json()['errors']==1
    assert db.horses.count_documents({})==0

def test_review_confirmation_current_actor_and_barn_boundaries_remain(client,isolated_app_database):
    db=isolated_app_database;prepare(db)
    body={'kind':'horses','rows':[{'name':'Unknown score'}]}
    assert client.post('/api/onboarding/csv-commit',headers=headers(),json=body).status_code==409
    assert client.post('/api/onboarding/csv-commit',json={**body,'reviewed':True}).status_code==401
    assert client.post('/api/horses',json={'name':'Unknown'}).status_code==401
    response=client.post('/api/horses',headers=headers(),json={'name':'Scoped horse','owner_id':'intake-owner'})
    assert response.status_code==200,response.text
    hid=response.json()['id']
    db.users.insert_one({'id':'foreign-manager','barn_id':'foreign','role':'barn_manager',
        'account_status':'active','role_status':'active','minor_status':'adult'})
    db.account_memberships.insert_one({'id':'foreign-member','user_id':'foreign-manager',
        'account_type':'facility','account_id':'foreign','barn_id':'foreign','role':'barn_manager',
        'membership_status':'active','role_status':'active'})
    assert client.get('/api/horses/'+hid,headers=headers('foreign-manager','barn_manager','foreign')).status_code==404
    db.users.update_one({'id':'intake-manager'},{'$set':{'account_status':'suspended'}})
    assert client.post('/api/onboarding/csv-commit',headers=headers(),json={**body,'reviewed':True}).status_code==401
    assert db.horses.count_documents({})==1
