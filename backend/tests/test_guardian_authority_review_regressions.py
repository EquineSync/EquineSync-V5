"""Reviewer-only current source/final rollback probes. No provider calls."""
import pytest
from core import student_contact_authority as authority
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import OperationFailure
from test_guardian_authority_transactions import setup,snapshot,create_guardian,contact
from test_participant_inbox_reads import headers,BARN
from test_participant_replies import counts

@pytest.mark.parametrize('change',['actor_membership','actor_disabled','facility_inactive'])
def test_current_manager_revoked_after_snapshot_cannot_mutate_guardian_authority(client,isolated_app_database,monkeypatch,change):
 db=setup(isolated_app_database); original=authority.current_actor;seen=[]
 async def interleave(*args,**kwargs):
  result=await original(*args,**kwargs)
  if not seen:
   seen.append(True)
   if change=='actor_membership':db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
   elif change=='actor_disabled':db.users.update_one({'id':'trainer'},{'$set':{'disabled':True}})
   else:db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
  return result
 monkeypatch.setattr(authority,'current_actor',interleave)
 response=create_guardian(client)
 assert seen and response.status_code in {403,404,409},response.text
 assert db.guardian_links.count_documents({'guardian_user_id':'extra-parent'})==0
 assert 'guardian_safeguarding_version' not in db.student_profiles.find_one({'id':'student-teen'})
 assert db.users.count_documents({authority.SERIAL:{'$exists':True}})==0
 assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}

@pytest.mark.parametrize('change',['guardian_disabled','link_revoked'])
def test_stop_contact_current_guardian_authority_cannot_change_between_read_and_fence(client,isolated_app_database,monkeypatch,change):
 db=setup(isolated_app_database);original=authority.current_actor;seen=[]
 async def interleave(*args,**kwargs):
  result=await original(*args,**kwargs)
  if not seen:
   seen.append(True)
   if change=='guardian_disabled':db.users.update_one({'id':'guardian'},{'$set':{'disabled':True}})
   else:db.guardian_links.update_one({'id':'link-guardian'},{'$set':{'status':'revoked'}})
  return result
 monkeypatch.setattr(authority,'current_actor',interleave)
 response=contact(client)
 assert seen and response.status_code in {403,404,409},response.text
 assert db.minor_contact_restrictions.count_documents({})==0
 assert 'guardian_safeguarding_version' not in db.student_profiles.find_one({'id':'student-teen'})
 assert db.users.count_documents({authority.SERIAL:{'$exists':True}})==0

@pytest.mark.parametrize('target',['revoked_membership','disabled_guardian'])
def test_link_creation_does_not_reintroduce_an_ineligible_guardian_via_stale_home_profile(client,isolated_app_database,target):
 db=setup(isolated_app_database)
 if target=='revoked_membership':db.account_memberships.update_one({'user_id':'extra-parent'},{'$set':{'membership_status':'revoked'}})
 else:db.users.update_one({'id':'extra-parent'},{'$set':{'disabled':True}})
 before=snapshot(db);response=create_guardian(client)
 assert response.status_code in {403,404,409},response.text
 assert snapshot(db)==before
