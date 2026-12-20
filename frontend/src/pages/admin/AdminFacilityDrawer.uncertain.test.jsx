import React from 'react';
import {render,screen,fireEvent,waitFor,within} from '@testing-library/react';
import AdminFacilityDrawer from './AdminFacilityDrawer';
import {api} from '../../lib/api';

// G5: the facility edit, disable and re-enable run under the server's action runner. A write that landed
// and lost its answer is now a coded 503 admin_action_uncertain, where it was a plain 500. The drawer's three
// actions show the server's own words for it, not their fallbacks, keep the change held, and confirm it by
// checking the same request: no second command and no new key. (No screen code changed for G5: these pin what
// the drawer already does with a coded detail.)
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

const ACTIONS=[
  ['the edit','admin_facility_editor','edit',BARN,'facility-edit-drawer','Could not save changes.',async()=>{
    fireEvent.click(await screen.findByTestId('facility-edit-btn'));
    fireEvent.change(await screen.findByTestId('facility-field-name'),{target:{value:'Hillside Farm'}});
    await waitFor(()=>expect(screen.getByTestId('facility-edit-save-btn')).toBeEnabled());
    fireEvent.click(screen.getByTestId('facility-edit-save-btn'));
  }],
  ['the disable','admin_facility_status_editor','disable',BARN,'facility-disable-dialog','Could not disable.',async()=>{
    fireEvent.click(await screen.findByTestId('facility-disable-btn'));
    fireEvent.change(await screen.findByTestId('facility-disable-reason-category'),{target:{value:'abuse'}});
    await waitFor(()=>expect(screen.getByTestId('facility-disable-confirm-btn')).toBeEnabled());
    fireEvent.click(screen.getByTestId('facility-disable-confirm-btn'));
  }],
  ['the re-enable','admin_facility_status_editor','reenable',{...BARN,status:'disabled'},'facility-reenable-dialog','Could not re-enable.',async()=>{
    fireEvent.click(await screen.findByTestId('facility-reenable-btn'));
    await waitFor(()=>expect(screen.getByTestId('facility-reenable-confirm-btn')).toBeEnabled());
    fireEvent.click(screen.getByTestId('facility-reenable-confirm-btn'));
  }],
];

test.each(ACTIONS)('%s whose answer was lost shows the server\'s words and confirms the same request',async(_,adapter,action,barn,panel,fallback,act)=>{
  serve(barn);
  api.post.mockRejectedValueOnce(uncertain());
  open();
  await act();
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  const [url,body]=api.post.mock.calls[0];
  expect(url).toBe(`/editor-commands/${adapter}/${action}`);
  const box=within(screen.getByTestId(panel));
  expect(await box.findByRole('alert')).toHaveTextContent(UNCERTAIN);
  expect(screen.queryByText(fallback)).not.toBeInTheDocument();
  expect(screen.queryByText(/Request failed with status code/)).not.toBeInTheDocument();
  // The change stays held: confirming it reads the same request back, and sends nothing again.
  fireEvent.click(box.getByText('Check saved action'));
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith(`/editor-commands/${adapter}/${action}/${encodeURIComponent(body.request_id)}`,expect.anything()));
  expect(api.post).toHaveBeenCalledTimes(1);
  // The completed receipt settles it: the panel closes, and the server's words go with it.
  await waitFor(()=>expect(screen.queryByTestId(panel)).not.toBeInTheDocument());
  expect(screen.queryByText(UNCERTAIN)).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
