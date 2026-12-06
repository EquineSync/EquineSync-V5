"""Actual seeder + audit on synthetic store; no app/services/.env."""
import asyncio,json
scope={}
src=open('/private/tmp/equinesync-pr487-9589afb/evidence/policy/probe_seed_intent.py').read().replace('/private/tmp/equinesync-pr487-9589afb/source','/private/tmp/equinesync-pr487-945a5ca/source')
exec(src[:src.index('async def main():')],scope)
async def main():
    db=scope['DB']();audit=scope['audit'];audit.db=db
    await db.audit_log.insert_one({'action':'synthetic.earlier'})
    async with audit.required_action(action='admin.seed',user={'id':'synthetic'},resource_type='system',resource_id='seed') as act:
        act.effect_started();await scope['run_seed'](db)
    kept=[r['action'] for r in db.audit_log.rows]
    assert kept==['synthetic.earlier','admin.seed.intent','admin.seed']
    print(json.dumps({'retained_actions':kept,'summary':act.summary(),'audit_delete_calls':[r for r in db.events if r[:2]==['delete_all','audit_log']]},indent=2))
asyncio.run(main())
