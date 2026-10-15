from datetime import date
from fastapi import APIRouter,Depends,Response
from pydantic import BaseModel,ConfigDict,Field
from core import trainer_legacy_binding as binding

class LegacyBindingIn(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    request_id:str=Field(min_length=8,max_length=128)
    program_id:str=Field(min_length=1,max_length=100)
    agreement_id:str=Field(min_length=1,max_length=100)
    agreement_version:int=Field(gt=0,strict=True)
    service_from:date
    service_through:date
    original_source_hash:str=Field(pattern='^[a-f0-9]{64}$')
    source_reference:str=Field(min_length=3,max_length=500)
    reason:str=Field(min_length=3,max_length=1000)
    confirmed:bool

def build_router(*,db,get_current_user):
    router=APIRouter()
    @router.get('/billing/trainer-legacy/{invoice_id}')
    async def review(invoice_id:str,response:Response,user=Depends(get_current_user)):
        response.headers['Cache-Control']='no-store'
        return await binding.review(db,user,invoice_id)
    @router.post('/billing/trainer-legacy/{invoice_id}/bind')
    async def bind(invoice_id:str,body:LegacyBindingIn,user=Depends(get_current_user)):
        return await binding.bind(db,user,invoice_id,body.model_dump(mode='json'))
    from core.finance_editor_commands import register
    register(router,db,get_current_user,'trainer_legacy')
    return router
