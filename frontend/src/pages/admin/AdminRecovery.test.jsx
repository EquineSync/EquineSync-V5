import React from 'react';
import {act,render,screen,fireEvent,waitFor} from '@testing-library/react';
import ConfirmActionModal from './ConfirmActionModal';
import useProtectedDraft from '../../hooks/useProtectedDraft';
import {api} from '../../lib/api';
let mockUser,options;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({activeBarn:{get:()=>null},api:{get:jest.fn(),post:jest.fn()}}));
jest.mock('../../hooks/useProtectedDraft',()=>({__esModule:true,default:jest.fn()}));
const props={open:true,subjectId:'target-a',action:'reject',title:'Reject application',confirmLabel:'Reject',noteLabel:'Reason',noteRequired:true,onConfirm:jest.fn(),onCancel:jest.fn()};
beforeEach(()=>{jest.clearAllMocks();mockUser={id:'admin',barn_id:'own',platform_role:'super_admin'};api.get.mockResolvedValue({data:{source_version:'source'}});useProtectedDraft.mockImplementation(o=>{options=o;return {ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:f=>f()};});});
test('restoring a reason requires a new explicit confirmation and exact target command',async()=>{
  api.post.mockImplementation((url,b)=>Promise.resolve({data:{state:'completed',adapter:'admin_user_action_editor',action:'reject',request_id:b.request_id,result:{id:'target-a',ok:true}}}));
  render(<ConfirmActionModal {...props}/>);await waitFor(()=>expect(api.get).toHaveBeenCalled());
  act(()=>options.onRestore({form:{note:'Retained explanation'},baseVersion:'source'}));
  expect(screen.getByTestId('admin-confirm-note')).toHaveValue('Retained explanation');expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId('admin-confirm-submit'));await waitFor(()=>expect(props.onConfirm).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith('/editor-commands/admin_user_action_editor/reject',expect.objectContaining({context:{subject_id:'target-a',record_id:'reject',source_version:'everyday-editor:v1'},data:{review_note:'Retained explanation'}}),{_expectedUser:'admin',_expectedBarn:'own'});
});
test('switching target while a command is in flight cannot clear or acknowledge the new target',async()=>{
  let resolve;api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
  const view=render(<ConfirmActionModal {...props}/>);await waitFor(()=>expect(api.get).toHaveBeenCalled());
  fireEvent.change(screen.getByTestId('admin-confirm-note'),{target:{value:'Old target reason'}});fireEvent.click(screen.getByTestId('admin-confirm-submit'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));const b=api.post.mock.calls[0][1];
  view.rerender(<ConfirmActionModal {...props} subjectId='target-b'/>);
  await act(async()=>resolve({data:{state:'completed',adapter:'admin_user_action_editor',action:'reject',request_id:b.request_id,result:{id:'target-a',ok:true}}}));
  expect(props.onConfirm).not.toHaveBeenCalled();expect(screen.getByTestId('admin-confirm-note')).toHaveValue('');expect(screen.getByTestId('admin-confirm-submit')).toBeDisabled();
});
test('revoking the platform role locks the currently open form immediately',async()=>{
  const view=render(<ConfirmActionModal {...props}/>);await waitFor(()=>expect(api.get).toHaveBeenCalled());
  fireEvent.change(screen.getByTestId('admin-confirm-note'),{target:{value:'Private'}});
  mockUser={...mockUser,platform_role:'read_only_auditor'};view.rerender(<ConfirmActionModal {...props}/>);
  expect(screen.getByTestId('admin-confirm-submit')).toBeDisabled();expect(screen.getByTestId('admin-confirm-note')).toHaveValue('');expect(api.post).not.toHaveBeenCalled();
});

test('changing ticket status preserves a separate unsent note and freezes it during submission',async()=>{
  const AdminSupportDrawer=require('./AdminSupportDrawer').default;
  api.get.mockImplementation(url=>Promise.resolve({data:url.includes('/editor-sources/')?{source_version:'source'}:{ticket:{id:'ticket',status:'new',subject:'Help',internal_notes:[]},recent_activity:[]}}));
  let resolve;api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
  render(<AdminSupportDrawer open ticketRef='st_ticket' onClose={()=>{}}/>);
  await waitFor(()=>expect(screen.getByTestId('admin-support-status-resolved')).not.toBeDisabled());
  fireEvent.change(screen.getByTestId('admin-support-note-input'),{target:{value:'Still composing this note'}});
  fireEvent.click(screen.getByTestId('admin-support-status-resolved'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId('admin-support-note-input')).toBeDisabled();
  const [url,body]=api.post.mock.calls[0];expect(url).toBe('/editor-commands/admin_support_editor/status');expect(body.context.record_id).toBe('status');
  await act(async()=>resolve({data:{state:'completed',adapter:'admin_support_editor',action:'status',request_id:body.request_id,result:{id:'st_ticket',ok:true}}}));
  expect(screen.getByTestId('admin-support-note-input')).toHaveValue('Still composing this note');
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([
  ['status',()=>fireEvent.click(screen.getByTestId('admin-support-status-resolved')),{status:'resolved'}],
  ['assign',()=>{fireEvent.change(screen.getByTestId('admin-support-assign-input'),{target:{value:'helper'}});fireEvent.click(screen.getByTestId('admin-support-assign-btn'));},{assignee_user_id:'helper'}],
  ['notes',()=>{fireEvent.change(screen.getByTestId('admin-support-note-input'),{target:{value:'Kept note'}});fireEvent.click(screen.getByTestId('admin-support-note-submit'));},{body:'Kept note'}],
])('a %s that was not applied shows its sentence and the ticket as it is now, and keeps the version last read',async(action,send,data)=>{
  const AdminSupportDrawer=require('./AdminSupportDrawer').default;
  const said='Nothing was saved by this action. Review the current records before another.';
  let now={status:'new',source:'source'},reread,hold=Promise.resolve();
  useProtectedDraft.mockImplementation(()=>({ready:true,status:'ready',preserve:async()=>true,complete:async()=>{},discard:async()=>{}}));
  api.get.mockImplementation(async url=>{if(url.includes('/editor-sources/'))return {data:{source_version:now.source}};
    await hold;return {data:{ticket:{id:'ticket',status:now.status,subject:'Help',internal_notes:[]},recent_activity:[]}};});
  api.post.mockImplementation((url,b)=>{hold=new Promise(r=>{reread=r;});now={status:'waiting',source:'changed'};return Promise.resolve({data:{state:'rejected',adapter:'admin_support_editor',action,request_id:b.request_id,rejection_code:'command_not_applied',retry_with_new_request:true,message:said}});});
  const tickets=()=>api.get.mock.calls.filter(([url])=>url==='/admin/portal/support/st_ticket').length;
  render(<AdminSupportDrawer open ticketRef='st_ticket' onClose={()=>{}}/>);
  await waitFor(()=>expect(screen.getByTestId('admin-support-status-resolved')).not.toBeDisabled());
  const read=tickets();await act(async()=>send());
  expect(tickets()).toBe(read+1);
  expect(screen.getByTestId('admin-support-status-in_progress')).toBeDisabled();  // until the ticket has been read again
  await act(async()=>reread());
  expect(await screen.findByText(said)).toBeInTheDocument();
  await waitFor(()=>expect(screen.getByTestId('admin-support-status-waiting')).toBeDisabled());
  expect(screen.getByTestId('admin-support-status-resolved')).not.toBeDisabled();
  if(action==='assign')expect(screen.getByTestId('admin-support-assign-input')).toHaveValue('helper');
  if(action==='notes')expect(screen.getByTestId('admin-support-note-input')).toHaveValue('Kept note');
  await act(async()=>send());
  expect(api.post).toHaveBeenCalledTimes(2);
  for(const [,body] of api.post.mock.calls)expect([body.base_version,body.data]).toEqual(['source',data]);
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});
test('while the action is being sent, Cancel, the X, Escape and the backdrop all leave the window open',async()=>{
  const view=render(<ConfirmActionModal {...props} busy/>);await waitFor(()=>expect(api.get).toHaveBeenCalled());
  expect(screen.getByTestId('admin-confirm-cancel')).toBeDisabled();expect(screen.getByTestId('admin-confirm-close')).toBeDisabled();
  fireEvent.keyDown(document.activeElement,{key:'Escape'});
  fireEvent.click(screen.getByTestId('admin-confirm-modal').querySelector('[data-admin-backdrop]'));
  expect(props.onCancel).not.toHaveBeenCalled();expect(screen.getByRole('dialog',{name:'Reject application'})).toBeInTheDocument();
  view.rerender(<ConfirmActionModal {...props}/>);
  fireEvent.keyDown(document.activeElement,{key:'Escape'});
  expect(props.onCancel).toHaveBeenCalledTimes(1);
});
