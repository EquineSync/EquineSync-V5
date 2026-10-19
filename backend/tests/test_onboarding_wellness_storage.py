"""Storage representability only; no new clinical score range or rounding."""
from bson import BSON
import pytest
from test_onboarding_horse_wellness_truth import prepare, headers

MIN_INT64=-(1<<63)
MAX_INT64=(1<<63)-1

def test_bson_codec_confirms_inclusive_signed64_storage_limits():
    for value in [MIN_INT64,MAX_INT64]:
        assert BSON(BSON.encode({'score':value})).decode()['score']==value
    for value in [MIN_INT64-1,MAX_INT64+1]:
        with pytest.raises(OverflowError):BSON.encode({'score':value})

@pytest.mark.parametrize('text,expected',[
    (str(MIN_INT64),MIN_INT64),
    (str((1<<63)-1024),(1<<63)-1024),
    # Preserve existing int(float) conversion, including boundary rounding.
    (str(MIN_INT64-1),MIN_INT64),
    ('9.223372036854775e18',(1<<63)-1024),
    ('1e-309',0),('0',0),('92.5',92),('-1',-1),('125',125),
])
def test_csv_representable_parsed_integer_keeps_existing_conversion(client,isolated_app_database,text,expected):
    db=isolated_app_database;prepare(db)
    preview=client.post('/api/onboarding/csv-preview',headers=headers(),json={
        'kind':'horses','csv_text':'name,wellness_score\nRepresentable horse,'+text+'\n'})
    assert preview.status_code==200 and preview.json()['row_reviews'][0]['status']=='ready',preview.text
    assert db.horses.count_documents({})==0
    saved=client.post('/api/onboarding/csv-commit',headers=headers(),json={
        'kind':'horses','rows':preview.json()['rows'],'reviewed':True})
    assert saved.status_code==200,saved.text
    assert saved.json()['created']==1 and saved.json()['pending']==0
    assert db.horses.find_one({'name':'Representable horse'})['wellness_score']==expected

@pytest.mark.parametrize('text',[
    '1e308','-1e308',str(1<<63),str(MIN_INT64-2048),
    # Although this raw decimal integer fits, legacy float conversion rounds
    # it to2^63. Hold it rather than change conversion or send an invalid insert.
    str(MAX_INT64),'9.223372036854776e18','1e19',
])
def test_csv_unrepresentable_parsed_integer_is_error_before_insert_not_uncertain(client,isolated_app_database,text):
    db=isolated_app_database;prepare(db)
    preview=client.post('/api/onboarding/csv-preview',headers=headers(),json={
        'kind':'horses','csv_text':'name,wellness_score\nUnrepresentable horse,'+text+'\n'})
    assert preview.status_code==200,preview.text
    body=preview.json();assert body['row_reviews'][0]['status']=='error'
    assert 'wellness' in ' '.join(body['row_reviews'][0]['messages']).lower()
    assert body['commit_allowed'] is False and db.horses.count_documents({})==0
    saved=client.post('/api/onboarding/csv-commit',headers=headers(),json={
        'kind':'horses','rows':body['rows'],'reviewed':True})
    assert saved.status_code==200,saved.text
    assert saved.json()['created']==0 and saved.json()['errors']==1 and saved.json()['pending']==0
    assert db.horses.count_documents({})==0

def test_mixed_csv_keeps_invalid_row_outside_ready_selection(client,isolated_app_database):
    db=isolated_app_database;prepare(db)
    preview=client.post('/api/onboarding/csv-preview',headers=headers(),json={
        'kind':'horses','csv_text':'name,wellness_score\nActual zero,0\nUnrepresentable horse,1e308\n'})
    assert preview.status_code==200,preview.text
    body=preview.json();assert [row['status'] for row in body['row_reviews']]==['ready','error']
    payload={'kind':'horses','rows':body['rows'],'reviewed':True}
    denied=client.post('/api/onboarding/csv-commit',headers=headers(),json={**payload,'selected_indexes':[1]})
    assert denied.status_code==409 and db.horses.count_documents({})==0
    saved=client.post('/api/onboarding/csv-commit',headers=headers(),json={**payload,'selected_indexes':[0]})
    assert saved.status_code==200,saved.text
    assert saved.json()['created']==1 and saved.json()['errors']==1 and saved.json()['pending']==0
    assert db.horses.find_one({})['wellness_score']==0
    replay=client.post('/api/onboarding/csv-commit',headers=headers(),json={**payload,'selected_indexes':[0]})
    assert replay.status_code==200 and replay.json()['batch_id']==saved.json()['batch_id']
    assert db.horses.count_documents({})==1

@pytest.mark.parametrize('value',[MIN_INT64,MAX_INT64])
def test_direct_integer_score_retains_exact_bson_limits(client,isolated_app_database,value):
    db=isolated_app_database;prepare(db)
    response=client.post('/api/horses',headers=headers(),json={
        'name':'Direct storage bound','owner_id':'intake-owner','wellness_score':value})
    assert response.status_code==200,response.text
    assert db.horses.find_one({})['wellness_score']==value

@pytest.mark.parametrize('value',[MIN_INT64-1,MAX_INT64+1,10**308])
def test_direct_unrepresentable_integer_has_validation_error_before_write(client,isolated_app_database,value):
    db=isolated_app_database;prepare(db)
    response=client.post('/api/horses',headers=headers(),json={
        'name':'Direct unrepresentable','owner_id':'intake-owner','wellness_score':value})
    assert response.status_code==422,response.text
    assert db.horses.count_documents({})==0
