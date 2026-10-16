"""Reconcile a known legacy processor refund without creating another refund."""
from datetime import datetime,timezone
from fastapi import HTTPException
from core import invoice_financial_commands as commands, barn_platform_fee as fee


def result_dict(value):
    return value if isinstance(value,dict) else value.to_dict()


async def finish(db,row,command,result):
    details=command.get('details') or {};result=result_dict(result)
    expected=details.get('amount_cents')
    reference=details.get('payment_intent') or details.get('charge')
    actual=result.get('payment_intent') if details.get('payment_intent') else result.get('charge')
    if not expected or not reference or result.get('id')!=command.get('provider_refund_id') or result.get('status')!='succeeded' or result.get('amount')!=expected or str(result.get('currency','')).upper()!='USD' or actual!=reference:
        raise HTTPException(409,'The exact processor refund is still unconfirmed. Keep this action held; do not submit another refund.')
    previous=row.get('refunds') or [];found=next((item for item in previous if item.get('id')==result['id']),None)
    if found:
        if round(found.get('amount',0)*100)!=expected or found.get('status')!='succeeded':raise HTTPException(409,'The recorded refund differs from its processor receipt')
        await commands.finish(db,row,command)
        return {'id':row['id'],'state':'completed'}
    original=details.get('initial_refunded_cents');ceiling=details.get('charged_cents')
    if not isinstance(original,int) or not isinstance(ceiling,int) or round((row.get('refunded_amount') or 0)*100)!=original or original+expected>ceiling:
        raise HTTPException(409,'The original refund balance requires issuer reconciliation')
    full=original+expected==ceiling;status='refunded' if full else 'partially_refunded'
    reversed_fee=fee.proportional_fee_reversal(details.get('platform_fee_cents') or 0,expected,ceiling,details.get('platform_fee_refunded_cents') or 0,is_full=full) if details.get('destination_account') else 0
    stamp=datetime.now(timezone.utc).isoformat()
    entry={'id':result['id'],'amount':expected/100,'currency':'usd','status':'succeeded','reason':details.get('reason'),
        'stripe_payment_intent_id':details.get('payment_intent'),'stripe_charge_id':details.get('charge'),'created_at':stamp,'created_by_user_id':command['actor_id'],'platform_fee_refunded_cents':reversed_fee}
    values={'refunded_amount':(original+expected)/100,'refunds':[*previous,entry],'status':status,'refund_status':status,'refunded_at':stamp}
    if reversed_fee or row.get('platform_fee_status'):
        values.update(platform_fee_refunded_cents=(details.get('platform_fee_refunded_cents') or 0)+reversed_fee,
                      platform_fee_status=fee.FEE_STATUS_REFUNDED if full else fee.FEE_STATUS_PARTIALLY_REFUNDED)
    scope={'id':row['id'],'barn_id':row.get('barn_id','primary'),'financial_command.id':command['id'],
           'refunds':row['refunds'] if 'refunds' in row else {'$exists':False},'refunded_amount':row['refunded_amount'] if 'refunded_amount' in row else {'$exists':False}}
    changed=await db.invoices.update_one(scope,{'$set':values})
    if changed.matched_count!=1:raise HTTPException(409,'Check this refund receipt before another action')
    await commands.finish(db,row,command)
    return {'id':row['id'],'state':'completed'}


async def reconcile(db,row,*,client):
    held=row.get('financial_command') or {}
    if held.get('kind')!='processor_refund':raise HTTPException(409,'No legacy processor refund is awaiting confirmation')
    command=await db[commands.COLLECTION].find_one({'_id':held['id'],'invoice_id':row['id'],'barn_id':row.get('barn_id','primary')})
    if not command or not command.get('provider_refund_id'):raise HTTPException(409,'No exact provider receipt is available. The original refund remains held for source reconciliation.')
    result=client().v1.refunds.retrieve(command['provider_refund_id'])
    return await finish(db,row,command,result)
