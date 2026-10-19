"""Current account association is scalar; malformed matched evidence stays held."""
import pytest
from core import ordinary_owner_messages as ordinary
from test_ordinary_owner_messages import setup, canonical_root, staff_read, recipients
from test_participant_inbox_reads import BARN

@pytest.mark.parametrize('uid', ['trainer', 'owner'])
@pytest.mark.parametrize('variant', ['duplicate_array_account', 'sole_array_account', 'array_member_with_valid', 'array_member_with_revoked'])
def test_final_snapshot_holds_matched_ambiguous_account_and_membership(client, isolated_app_database, monkeypatch, uid, variant):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    official_before = {name:list(db[name].find({})) for name in ['messages','message_send_commands','notifications','message_attachments']}
    original = ordinary.snapshot_rows
    reached = []
    async def interleave(collection, pipeline):
        if not reached:
            reached.append(True)
            if variant == 'duplicate_array_account':
                db.users.insert_one({'id':[uid], 'role':'trainer' if uid=='trainer' else 'horse_owner',
                    'minor_status':'under_13', 'account_status':'active', 'barn_id':BARN})
            elif variant == 'sole_array_account':
                db.users.update_one({'id':uid}, {'$set':{'id':[uid], 'minor_status':'adult'}})
            else:
                if variant == 'array_member_with_revoked':
                    db.account_memberships.update_one({'user_id':uid}, {'$set':{'membership_status':'revoked'}})
                db.account_memberships.insert_one({'id':'array-user-member','user_id':[uid],'account_id':BARN,
                    'barn_id':BARN,'account_type':'facility','membership_status':'active', 'role_status':'active',
                    'role':'trainer' if uid=='trainer' else 'horse_owner'})
        return await original(collection, pipeline)
    monkeypatch.setattr(ordinary,'snapshot_rows',interleave)
    first = staff_read(client, root)
    assert reached and first.status_code in {403,404,409}, first.text
    second = staff_read(client, root)
    assert second.status_code in {403,404,409}, second.text
    assert all('Synthetic existing canonical root.' not in r.text for r in [first,second])
    lookup = recipients(client)
    assert lookup.status_code in {403,404,409} or (lookup.status_code==200 and lookup.json()['recipients']==[]),lookup.text
    assert {name:list(db[name].find({})) for name in official_before}==official_before


def test_canonical_current_scalar_account_and_memberships_still_read(client, isolated_app_database):
    db=setup(isolated_app_database);root=canonical_root(client)
    first=staff_read(client,root);second=staff_read(client,root)
    assert first.status_code==second.status_code==200,(first.text,second.text)
    assert first.json()==second.json()
    assert [v['recipient_id'] for v in recipients(client).json()['recipients']]==['owner']
    assert db.messages.count_documents({})==4 and db.message_send_commands.count_documents({})==1
