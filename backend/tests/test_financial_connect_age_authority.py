"""FD41: management/professional role never overrides financial age gates.
Actual mounted routes, no sockets/providers, and concrete adult positive controls.
"""
import copy,socket
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.billing_access import REFUSAL
from routes import billing,service_provider_payments as providers,trainer_billing_packages as trainers
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

SURFACES=[('barn',role,'/billing/connect') for role in ('admin','barn_owner','barn_manager')]+[('trainer','trainer','/trainer/connect')]+[('provider',role,'/service-provider/connect') for role in ('service_provider','veterinarian','farrier')]
class DB:
    def __init__(self):
        self.reads=[];self.writes=[]
        self.rows={
            'provider_invoices':[{'id':'invoice','barn_id':'barn','owner_id':'actor','provider_user_id':'provider','provider_name':'Synthetic provider','total':695,'status':'open','currency':'USD'}],
            'trainer_package_purchases':[{'id':'purchase','barn_id':'barn','purchased_by_user_id':'actor','trainer_user_id':'trainer','amount_cents':32100,'status':'active','lesson_credits_total':4,'lesson_credits_remaining':3}],
        }
    def __getitem__(self,name):return self.__getattr__(name)
    def __getattr__(self,name):
        db=self
        class Collection:
            async def find_one(self,query,projection=None):
                db.reads.append((name,query))
                if name in db.rows:return next((copy.deepcopy(row) for row in db.rows[name] if all(row.get(k)==v for k,v in query.items())),None)
                return {'id':'barn','name':'Synthetic barn','stripe_connect_account_id':'acct_SYNTHETIC','stripe_connect_status':'active'}
            def find(self,query,projection=None):
                db.reads.append((name,query))
                rows=[copy.deepcopy(row) for row in db.rows.get(name,[]) if all(row.get(k)==v for k,v in query.items())]
                class Cursor:
                    def sort(self,*args,**kwargs):return self
                    async def to_list(self,length):return rows[:length]
                return Cursor()
            async def update_one(self,*args,**kwargs):db.writes.append((name,args));raise AssertionError('No DB writes expected')
        return Collection()
@pytest.fixture(autouse=True)
def hermetic(monkeypatch):
    def blocked(*a,**k):raise AssertionError('Network disabled')
    monkeypatch.setattr(socket.socket,'connect',blocked);monkeypatch.setattr(socket.socket,'connect_ex',blocked)
    monkeypatch.setenv('STRIPE_API_KEY','rk_test_synthetic_not_a_credential');monkeypatch.setenv('APP_BASE_URL','https://synthetic.invalid')

def app_for(monkeypatch,surface,role,minor_status,extra=None):
    db=DB();user={'id':'actor','barn_id':'barn','role':role,'stripe_connect_account_id':'acct_SYNTHETIC','stripe_connect_status':'active','email':'synthetic@example.com'}
    if minor_status is not None:user['minor_status']=minor_status
    user.update(extra or {})
    mod={'barn':billing,'trainer':trainers,'provider':providers}[surface]
    provider_calls=[]
    def new_client(*args,**kwargs):
        provider_calls.append('client')
        links=SimpleNamespace(create=lambda **kw:(provider_calls.append('account_link') or {'url':'https://synthetic.invalid/link'}))
        return SimpleNamespace(v1=SimpleNamespace(account_links=links))
    monkeypatch.setattr(mod,'stripe_client',new_client)
    payout=AsyncMock(return_value={'count':1,'synthetic_private_payout_cents':23456})
    monkeypatch.setattr(mod.payouts,'payout_summary',payout)
    monkeypatch.setattr(mod.audit,'record',AsyncMock())
    async def current():return copy.deepcopy(user)
    async def unused_list(*a,**kw):raise AssertionError('Unrelated route invoked')
    api=FastAPI();kwargs={'db':db,'get_current_user':current}
    if surface=='barn':kwargs.update(list_collection=unused_list,clean=lambda x:x,new_id=lambda:'synthetic-id')
    api.include_router(mod.build_router(**kwargs),prefix='/api')
    return TestClient(api),db,provider_calls,payout

@pytest.mark.parametrize('surface,role,path',SURFACES)
@pytest.mark.parametrize('minor_status',['minor_13_to_17','under_13','unknown'])
@pytest.mark.parametrize('action',['status','onboarding-link'])
def test_minor_or_unknown_financial_connect_denied_before_data_or_provider(monkeypatch,surface,role,path,minor_status,action):
    client,db,calls,payout=app_for(monkeypatch,surface,role,minor_status)
    with client:
        response=client.get('/api'+path+'/status') if action=='status' else client.post('/api'+path+'/onboarding-link',json={'business_type':'individual'})
    assert response.status_code==403
    assert response.json()=={'detail':REFUSAL}
    assert not db.reads and not db.writes and not calls and payout.await_count==0
    assert 'acct_SYNTHETIC' not in response.text and '23456' not in response.text

@pytest.mark.parametrize('surface,role,path',SURFACES)
@pytest.mark.parametrize('minor_status',['adult',None])
def test_adult_existing_role_retains_connect_status_and_explicit_onboarding(monkeypatch,surface,role,path,minor_status):
    client,db,calls,payout=app_for(monkeypatch,surface,role,minor_status)
    with client:
        response=client.get('/api'+path+'/status');assert response.status_code==200
        assert response.json()['stripe_connect_account_id']=='acct_SYNTHETIC' and response.json()['payouts']['count']==1
        response=client.post('/api'+path+'/onboarding-link',json={'business_type':'individual'});assert response.status_code==200
        assert response.json()['url']=='https://synthetic.invalid/link'
    assert calls==['client','account_link'] and payout.await_count==1 and not db.writes

@pytest.mark.parametrize('surface,role,path',[('trainer','trainer','/trainer/packages'),('provider','farrier','/service-provider/invoices'),('provider','service_provider','/service-provider/payee-options')])
def test_same_financial_helper_blocks_list_or_payee_disclosure(monkeypatch,surface,role,path):
    client,db,calls,payout=app_for(monkeypatch,surface,role,'minor_13_to_17')
    with client:response=client.get('/api'+path)
    assert response.status_code==403 and response.json()=={'detail':REFUSAL}
    assert not db.reads and not db.writes and not calls

PAYER_READS=[
    ('provider','/provider-invoices'),
    ('provider','/provider-invoices/invoice/pricing'),
    ('provider','/provider-invoices/invoice/branding'),
    ('provider','/provider-invoices/payment-options'),
    ('trainer','/trainer-package-purchases'),
]

@pytest.mark.parametrize('surface,path',PAYER_READS)
@pytest.mark.parametrize('minor_status',['minor_13_to_17','under_13','unknown'])
def test_minor_payer_link_does_not_disclose_financial_records(monkeypatch,surface,path,minor_status):
    client,db,calls,payout=app_for(monkeypatch,surface,'horse_owner',minor_status)
    with client:response=client.get('/api'+path)
    assert response.status_code==403 and response.json()=={'detail':REFUSAL}
    assert not db.reads and not db.writes and not calls

@pytest.mark.parametrize('surface,path',PAYER_READS)
def test_adult_payer_reads_concrete_owned_financial_records(monkeypatch,surface,path):
    client,db,calls,payout=app_for(monkeypatch,surface,'horse_owner','adult')
    with client:response=client.get('/api'+path)
    assert response.status_code==200
    result=response.json()
    if path=='/provider-invoices':
        assert result[0]['id']=='invoice' and result[0]['financial_projection']['issued_amount_cents']==69500
    elif path.endswith('/pricing'):assert result['buyer_price_cents']==73670
    elif path.endswith('/branding'):assert result['display_name']=='Synthetic provider'
    elif path.endswith('/payment-options'):assert [option['rail'] for option in result['rails']]==['card','bank_transfer']
    else:assert result[0]['id']=='purchase' and result[0]['financial_projection']['available_credits']==3
    assert not db.writes and not calls

@pytest.mark.parametrize('surface,path,body,role,extra',[
    ('provider','/provider-invoices/invoice/checkout',{},'horse_owner',{}),
    ('trainer','/trainer-packages/package/purchase',{'rider_id':'rider'},'horse_owner',{}),
    ('trainer','/admin/billing/trainer-package-purchases/purchase/resync',{},'admin',{'platform_role':'billing_admin','_privileged_session':proven_verdict()}),
    ('provider','/admin/provider-invoices/run',{},'admin',{'platform_role':'billing_admin','_privileged_session':proven_verdict()}),
])
@pytest.mark.parametrize('minor_status',['minor_13_to_17','under_13','unknown'])
def test_minor_financial_actions_stop_before_lookup_or_effect(monkeypatch,surface,path,body,role,extra,minor_status):
    client,db,calls,payout=app_for(monkeypatch,surface,role,minor_status,extra)
    with client:response=client.post('/api'+path,json=body)
    assert response.status_code==403 and response.json()=={'detail':REFUSAL}
    assert not db.reads and not db.writes and not calls
