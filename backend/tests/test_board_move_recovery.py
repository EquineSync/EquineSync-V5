import asyncio
from datetime import date
from unittest.mock import AsyncMock
import pytest
from tests.test_trainer_billing_authority import scenario

async def setup(db,actors,holder):
    holder['actor']=actors['facility']
    await db.users.update_one({'id':'payer'},{'$set':{'role':'horse_owner'}})
    await db.horses.insert_one({'id':'horse','barn_id':'barn','owner_id':'payer','name':'Horse','board_item_id':'stall','board_level':'Stall'})
    await db.invoice_quick_items.insert_many([{'id':key,'barn_id':'barn','description':key.title(),'unit_amount':price,'billing_kind':'recurring','category':'board','active':True} for key,price in [('stall',650),('pasture',400)]])


def test_board_move_receipt_after_notification_failure_does_not_repeat_proration(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder)
        notice=AsyncMock(side_effect=RuntimeError('notification outcome unknown'))
        monkeypatch.setattr('routes.recurring_charges.notify_owner_billing',notice)
        payload={'horse_id':'horse','to_catalog_item_id':'pasture','effective_date':date.today().isoformat()}
        version=(await c.get('/api/editor-sources/finance_recurring',params={'subject_id':'barn'})).json()['source_version']
        command={'request_id':'move-request-0001','base_version':version,'context':{'subject_id':'barn','record_id':None,'source_version':'everyday-editor:v1'},'data':{'payload':payload}}
        with pytest.raises(RuntimeError):await c.post('/api/editor-commands/finance_recurring/board_move',json=command)
        charge=await db.recurring_charges.find_one({})
        assert charge['last_board_move_id']=='move-request-0001'
        assert (await db.horses.find_one({'id':'horse'}))['board_move_command']
        receipt=await c.get('/api/editor-commands/finance_recurring/board_move/move-request-0001')
        assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
        assert not (await db.horses.find_one({'id':'horse'}))['board_move_command']
        assert await db.recurring_charges.count_documents({})==1 and await db.board_moves.count_documents({})==1 and notice.await_count==1
        assert await db.recurring_charges.find_one({})==charge
    asyncio.run(scenario(run,monkeypatch))


def test_concurrent_board_charge_creation_cannot_create_duplicate_active_board(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder)
        payload={'owner_id':'payer','horse_id':'horse','description':'Monthly board','items':[{'description':'Stall','quantity':1,'unit_amount':650,'catalog_item_id':'stall'}],'start_date':date.today().isoformat(),'day_of_month':1,'due_days':7}
        result=await asyncio.gather(*[c.post('/api/recurring-charges',json=payload) for _ in range(2)])
        assert sorted(r.status_code for r in result)==[200,409],[(r.status_code,r.text) for r in result]
        assert await db.recurring_charges.count_documents({'active':True})==1
        assert not (await db.horses.find_one({'id':'horse'}))['board_move_command']
    asyncio.run(scenario(run,monkeypatch))
