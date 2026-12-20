import React from 'react';
import {render,screen,fireEvent,waitFor,within} from '@testing-library/react';
import AdminFacilityDrawer from './AdminFacilityDrawer';
import {api} from '../../lib/api';

// G5: edits to one facility are ordered. An edit that a later save overtook is not applied, and its receipt
// carries the facility edit's own words. The drawer shows them and releases the action: nothing is left held, the
// typed input stays, and the admin can reload the facility and edit again.
let mockUser;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn(),patch:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));
jest.mock('../../hooks/useProtectedDraft',()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));

const UNCERTAIN='This action may have been applied; its confirmation was lost. Repeat it with the same Idempotency-Key to confirm it. It will not be applied twice.';
const uncertain=()=>Object.assign(new Error('Request failed with status code 503'),{response:{status:503,data:{detail:{
  code:'admin_action_uncertain',message:UNCERTAIN,action_id:'act-1',idempotency_key:'ignored',audit_outcome:'uncertain'}}}});
const BARN={id:'barn-1',name:'Hillside',status:'active',created_at:'2026-10-01T10:00:00+00:00'};
const completed=(adapter,action,request_id)=>({data:{request_id,adapter,action,state:'completed',result:{id:'barn-1',ok:true}}});
const serve=(barn)=>api.get.mockImplementation(url=>{
  if(url==='/admin/portal/me')return Promise.resolve({data:{capabilities:{facilities_write:true,facilities_status_write:true}}});
  if(url.startsWith('/editor-sources/'))return Promise.resolve({data:{source_version:'barn-v1'}});
  if(url.startsWith('/editor-commands/')){const [,,adapter,action,request_id]=url.split('/');return Promise.resolve(completed(adapter,action,request_id));}
  return Promise.resolve({data:{barn,usage:{}}});
});
const open=()=>render(<AdminFacilityDrawer open barnId='barn-1' onClose={jest.fn()} onChanged={jest.fn()}/>);

beforeEach(()=>{jest.clearAllMocks();mockUser={id:'operator',barn_id:'hq',role:'horse_owner',platform_role:'super_admin'};});

const LATE='This facility was changed after you opened it, so your edit was not saved. Reload the facility and make your edit again.';

test('an edit that a later save overtook says the facility changed, and is released',async()=>{
  serve(BARN);
  api.post.mockImplementation((url,body)=>Promise.resolve({data:{state:'rejected',request_id:body.request_id,adapter:'admin_facility_editor',
    action:'edit',rejection_code:'command_not_applied',retry_with_new_request:true,message:LATE}}));
  open();
  fireEvent.click(await screen.findByTestId('facility-edit-btn'));
  fireEvent.change(await screen.findByTestId('facility-field-name'),{target:{value:'Hillside Farm'}});
  await waitFor(()=>expect(screen.getByTestId('facility-edit-save-btn')).toBeEnabled());
  fireEvent.click(screen.getByTestId('facility-edit-save-btn'));
  const box=within(screen.getByTestId('facility-edit-drawer'));
  expect(await box.findByRole('alert')).toHaveTextContent(LATE);
  expect(box.queryByText('Check saved action')).not.toBeInTheDocument();  // released, not held
  expect(screen.getByTestId('facility-field-name')).toHaveValue('Hillside Farm');  // the typed edit stays
  expect(screen.queryByText('Could not save changes.')).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('a save after someone else saved says the facility changed, and holds nothing',async()=>{
  serve(BARN);
  api.post.mockRejectedValue({response:{status:409,data:{detail:{code:'editor_command_rejected',message:LATE}}}});
  open();
  fireEvent.click(await screen.findByTestId('facility-edit-btn'));
  fireEvent.change(await screen.findByTestId('facility-field-name'),{target:{value:'Hillside Farm'}});
  await waitFor(()=>expect(screen.getByTestId('facility-edit-save-btn')).toBeEnabled());
  fireEvent.click(screen.getByTestId('facility-edit-save-btn'));
  const box=within(screen.getByTestId('facility-edit-drawer'));
  expect(await box.findByRole('alert')).toHaveTextContent(LATE);
  expect(box.queryByText('Check saved action')).not.toBeInTheDocument();  // nothing was stored, so nothing is held
  expect(screen.getByTestId('facility-field-name')).toHaveValue('Hillside Farm');  // the typed edit stays
  expect(screen.queryByText('Could not save changes.')).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
