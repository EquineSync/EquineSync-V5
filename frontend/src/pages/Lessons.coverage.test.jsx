import React from 'react';
import { render,screen,waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},fmtDate:s=>s,fmtTime:s=>s,track:jest.fn()}));
jest.mock('../context/AuthContext',()=>({useAuth:jest.fn()}));
jest.mock('../components/TrainerPackagesPanel',()=>()=>null);
jest.mock('../components/ScheduleChangeProposalPanel',()=>()=>null);
jest.mock('../components/LessonRequestQueue',()=>()=>null);
jest.mock('../components/LessonOpeningsEditor',()=>()=>null);
jest.mock('../components/LessonHorseChoices',()=>()=>null);
jest.mock('../components/LessonQuestions',()=>()=>null);
jest.mock('../components/QuickAddSheet',()=>()=>null);
const mockSaved=new Map();
const mockPreserve=jest.fn();
jest.mock('../hooks/useProtectedDraft',()=>({__esModule:true,default:options=>{
  const React=require('react');
  const actor=require('../context/AuthContext').useAuth().user;
  const key=JSON.stringify([actor.id,actor.barn_id,options.adapter,options.subjectId,options.recordId]);
  React.useEffect(()=>{if(mockSaved.has(key))options.onRestore(mockSaved.get(key));},[]);
  return {ready:true,status:'ready',preserve:async value=>{mockPreserve(value);mockSaved.set(key,value);return true;},
    complete:async()=>{mockSaved.delete(key);return true;},guardLeave:f=>f()};
}}));
import {api} from '../lib/api';
import {useAuth} from '../context/AuthContext';
import {toast} from 'sonner';
import Lessons from './Lessons';
const base={id:'l1',rider_id:'r1',rider_name:'Riley',trainer_id:'t1',start_time:'2026-10-19T10:00:00',duration_min:45,status:'scheduled',completed:false};
let rows;
function loads(){api.get.mockImplementation(async(url)=>{
  if(url.startsWith('/editor-sources/'))return{data:{source_version:'current-reviewed-lesson',review:[]}};
  if(url==='/lessons')return{data:rows};
  if(url==='/riders')return{data:[{id:'r1',full_name:'Riley',minor_status:'adult'}]};
  return{data:[]};
});}
const mount=()=>render(<MemoryRouter><Lessons/></MemoryRouter>);
const receipt=(body,action='complete',state='completed')=>({data:{request_id:body.request_id,adapter:'lesson_completion',action,state,result:{id:'l1',ok:true}}});
beforeEach(()=>{jest.clearAllMocks();mockSaved.clear();rows=[{...base}];useAuth.mockReturnValue({user:{id:'t1',role:'trainer',barn_id:'b1'}});loads();});

test('current coverage hold is visible after a reload and cannot mark delivery or use a credit',async()=>{
 rows=[{...base,completion_review:{code:'lesson_coverage_review_required',message:'Private terms never appear',effect:'not_recorded'}}];
 mount();expect(await screen.findByTestId('lesson-complete-l1')).toBeDisabled();
 expect(screen.getByText(/Ask the assigned trainer/)).toBeVisible();
 expect(screen.queryByText('done')).not.toBeInTheDocument();
 await userEvent.click(screen.getByRole('button',{name:'Refresh status'}));
 expect(api.post).not.toHaveBeenCalled();expect(screen.queryByText('Private terms never appear')).not.toBeInTheDocument();
});

test('structured known preflight rejection becomes plain error without success or uncertain replay',async()=>{
 api.post.mockRejectedValue({response:{status:409,data:{detail:{code:'editor_command_rejected',message:'Completion not recorded — coverage review needed.'}}}});
 mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 expect(await screen.findByRole('alert')).toHaveTextContent('Completion not recorded — coverage review needed.');
 expect(screen.queryByText(/Result not confirmed/)).not.toBeInTheDocument();
 expect(toast.success).not.toHaveBeenCalled();
 expect(api.post).toHaveBeenCalledTimes(1);
});

test('exact server rejected no-effect receipt clears pending and reloads current review state',async()=>{
 api.post.mockImplementation(async(path,body)=>{rows=[{...base,completion_review:{code:'lesson_coverage_review_required'}}];return{data:{request_id:body.request_id,adapter:'lesson_completion',action:'complete',state:'rejected',rejection_code:'lesson_completion_not_applied',requires_source_review:true,message:'Completion not recorded — coverage review needed.'}};});
 mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 expect(await screen.findByRole('alert')).toHaveTextContent('Completion not recorded');
 expect(screen.getByTestId('lesson-complete-l1')).toBeDisabled();
 expect(screen.queryByText(/Result not confirmed/)).not.toBeInTheDocument();expect(toast.success).not.toHaveBeenCalled();
});

test('uncertain response retains exact private pending locator and only reads receipt across remount',async()=>{
 api.post.mockRejectedValue(new Error('Connection lost'));
 let view=mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 expect(await screen.findByText(/Result not confirmed/)).toBeVisible();
 const pending=mockPreserve.mock.calls.find(([value])=>value.pendingCreate)?.[0].pendingCreate;
 expect(pending).toMatchObject({action:'complete',state:'unknown'});
 view.unmount();
 api.get.mockImplementation(async url=>{
  if(url.startsWith('/editor-commands/lesson_completion/complete/'))return{data:{request_id:pending.request_id,adapter:'lesson_completion',action:'complete',state:'pending'}};
  if(url.startsWith('/editor-sources/'))return{data:{source_version:'current-reviewed-lesson'}};
  return{data:url==='/lessons'?rows:[]};
 });
 view=mount();expect(await screen.findByText(/Result not confirmed/)).toBeVisible();
 await userEvent.click(screen.getByRole('button',{name:'Refresh status'}));
 await waitFor(()=>expect(api.get).toHaveBeenCalledWith(`/editor-commands/lesson_completion/complete/${pending.request_id}`,expect.any(Object)));
 expect(api.post).toHaveBeenCalledTimes(1);expect(screen.getByTestId('lesson-complete-l1')).toBeDisabled();
 expect(toast.success).not.toHaveBeenCalled();
});

test('verified receipt refreshes authoritative delivery and attribution without repeating POST',async()=>{
 let pending;
 api.post.mockImplementation(async(path,body)=>{pending=body;throw new Error('Lost result');});
 mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 await screen.findByText(/Result not confirmed/);
 rows=[{...base,completed:true,completion_state:{delivery:'recorded',allocation:'used'}}];
 api.get.mockImplementation(async url=>{
  if(url.startsWith('/editor-commands/lesson_completion/complete/'))return receipt(pending);
  if(url.startsWith('/editor-sources/'))return{data:{source_version:'new-lesson-version'}};
  return{data:url==='/lessons'?rows:[]};
 });
 await userEvent.click(screen.getByRole('button',{name:'Refresh status'}));
 expect(await screen.findByText('done')).toBeVisible();expect(api.post).toHaveBeenCalledTimes(1);
 expect(await screen.findByTestId('lesson-reopen-l1')).toBeEnabled();
});

test('historical completed receipt after later reopen renders current scheduled state without replay',async()=>{
 let pending;
 api.post.mockImplementation(async(path,body)=>{pending=body;throw new Error('Lost historical result');});
 mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 await screen.findByText(/Result not confirmed/);
 // Another authorized action has since restored the exact credit. The
 // historical command acknowledgement must not overwrite this current read.
 rows=[{...base,completed:false,reopened_at:'2026-10-19T12:00:00Z',completion_state:{delivery:'not_recorded',allocation:'not_used'}}];
 api.get.mockImplementation(async url=>{
  if(url.startsWith('/editor-commands/lesson_completion/complete/'))return receipt(pending);
  if(url.startsWith('/editor-sources/'))return{data:{source_version:'current-reopened-lesson'}};
  return{data:url==='/lessons'?rows:[]};
 });
 await userEvent.click(screen.getByRole('button',{name:'Refresh status'}));
 await waitFor(()=>expect(screen.getByTestId('lesson-complete-l1')).toBeEnabled());
 expect(screen.getByText('scheduled')).toBeVisible();
 expect(screen.queryByText('done')).not.toBeInTheDocument();
 expect(screen.queryByTestId('lesson-reopen-l1')).not.toBeInTheDocument();
 expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(['review_required','unconfirmed'])('recorded delivery with %s allocation never says all done or enables undo',async allocation=>{
 rows=[{...base,completed:true,completion_state:{delivery:'recorded',allocation}}];mount();
 expect(await screen.findByTestId('lesson-reopen-l1')).toBeDisabled();
 expect(screen.getByText('delivery recorded · package use needs review')).toBeVisible();
 expect(screen.queryByText('done')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});

test('failure to preserve the private command prevents submission',async()=>{
 mockPreserve.mockImplementationOnce(()=>{throw new Error('Private custody unavailable');});
 mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 await screen.findByRole('alert');expect(api.post).not.toHaveBeenCalled();
});

test('a verified command with failed authoritative refresh stays disabled until current status returns',async()=>{
 let posted=false;
 api.post.mockImplementation(async(path,body)=>{posted=true;return receipt(body);});
 const before=api.get.getMockImplementation();
 api.get.mockImplementation(async url=>{if(url==='/lessons' && posted)throw new Error('Current list unavailable');return before(url);});
 mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 expect(await screen.findByText(/Action recorded — refresh/)).toBeVisible();
 expect(screen.getByTestId('lesson-complete-l1')).toBeDisabled();
 expect(screen.queryByText(/Result not confirmed/)).not.toBeInTheDocument();
 api.get.mockImplementation(before);rows=[{...base,completed:true,completion_state:{delivery:'recorded',allocation:'used'}}];
 await userEvent.click(screen.getByRole('button',{name:'Refresh status'}));
 expect(await screen.findByText('done')).toBeVisible();expect(api.post).toHaveBeenCalledTimes(1);
});

test('late completion result cannot refill another current actor workspace',async()=>{
 let resolve;
 api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
 const view=mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
 const body=api.post.mock.calls[0][1];
 rows=[{...base,id:'l2',rider_name:'Current context rider'}];
 useAuth.mockReturnValue({user:{id:'t2',role:'trainer',barn_id:'b2'}});
 view.rerender(<MemoryRouter><Lessons/></MemoryRouter>);
 expect(await screen.findByTestId('lesson-complete-l2')).toBeVisible();
 resolve(receipt(body));await waitFor(()=>expect(screen.queryByText(/Result not confirmed/)).not.toBeInTheDocument());
 expect(screen.getByText('Current context rider')).toBeVisible();expect(screen.queryByText('done')).not.toBeInTheDocument();
 expect(api.post).toHaveBeenCalledTimes(1);
});

test('cancelled current row still offers receipt-only reconciliation for its retained uncertain action',async()=>{
 let pending;
 api.post.mockImplementation(async(path,body)=>{pending=body;throw new Error('Lost original result');});
 let view=mount();await userEvent.click(await screen.findByTestId('lesson-complete-l1'));await screen.findByText(/Result not confirmed/);
 view.unmount();rows=[{...base,cancelled:true,status:'cancelled'}];
 const previous=api.get.getMockImplementation();
 api.get.mockImplementation(async url=>url.startsWith('/editor-commands/lesson_completion/complete/')?{data:{request_id:pending.request_id,adapter:'lesson_completion',action:'complete',state:'pending'}}:previous(url));
 view=mount();expect(await screen.findByText(/Result not confirmed/)).toBeVisible();
 expect(screen.queryByTestId('lesson-complete-l1')).not.toBeInTheDocument();
 await userEvent.click(screen.getByRole('button',{name:'Refresh status'}));
 expect(api.post).toHaveBeenCalledTimes(1);expect(screen.getByText('cancelled')).toBeVisible();
});

test('shows the returned fraction and original agreement version on the trainer lesson', async () => {
  rows = [{...base, cancelled: true, allowance_uses: [{id: 'use-1', lesson_id: base.id,
    agreement_id: 'agreement-1', version: 1, kind: 'late_cancel', unit_quarters: 2, state: 'returned'}]}];
  mount();
  expect(await screen.findByRole('list', {name: 'Agreement allowance history'}))
    .toHaveTextContent('Late cancellation · 0.5 units returned · Agreement agreement-1, version 1');
});

const lateUse=changes=>({id:'use-1',lesson_id:base.id,agreement_id:'agreement-1',version:1,kind:'late_cancel',unit_quarters:2,state:'used',...changes});
const lateRows=changes=>[{...base,cancelled:true,status:'cancelled',cancel_late:true,allowance_state:'used',allowance_uses:[lateUse(changes)]}];
const returnName='Return Unit for Riley';

test('FF-14-R002 a trainer returns a late-cancelled unit once, and the lesson then says returned',async()=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 expect(screen.getByText(/used 0.5 units/)).toBeVisible();
 expect(api.post).not.toHaveBeenCalled();
 await userEvent.type(screen.getByLabelText('Reason (optional)'),'  Family emergency ');
 api.post.mockImplementation(async()=>{rows=lateRows({state:'returned'});return{data:{id:base.id,allowance_state:'returned'}};});
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 await waitFor(()=>expect(screen.getByRole('list',{name:'Agreement allowance history'})).toHaveTextContent('0.5 units returned'));
 expect(api.post).toHaveBeenCalledTimes(1);
 const [path,body]=api.post.mock.calls[0];
 expect(path).toBe('/lessons/l1/allowance-return');
 expect(body).toEqual({request_id:expect.stringMatching(/^.{8,128}$/),reason:'Family emergency'});
 expect(toast.success).toHaveBeenCalledWith('Unit returned');
 expect(screen.queryByRole('button',{name:/Return Unit/})).toBeNull();
});

test.each([
 ['a completed lesson',{kind:'completed'},'trainer'],
 ['a unit already returned',{state:'returned'},'trainer'],
 ['a manager',{},'barn_manager'],
])('FF-14-R002 %s offers no return',async(_name,changes,role)=>{
 useAuth.mockReturnValue({user:{id:'t1',role,barn_id:'b1'}});rows=lateRows(changes);mount();
 expect(await screen.findByTestId('lesson-l1')).toBeVisible();
 expect(screen.queryByRole('button',{name:/Return Unit/})).toBeNull();
});

test('FF-14-R002 a lost answer is checked with the same request, never sent as a second return',async()=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 await userEvent.type(screen.getByLabelText('Reason (optional)'),'Snow day');
 api.post.mockRejectedValueOnce(new Error('Network Error'));
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm this return. Check again. It won’t be returned twice.');
 expect(screen.getByLabelText('Reason (optional)')).toBeDisabled();
 expect(screen.queryByRole('button',{name:'Close'})).toBeNull();
 api.post.mockImplementation(async()=>{rows=lateRows({state:'returned'});return{data:{id:base.id,allowance_state:'returned'}};});
 await userEvent.click(screen.getByRole('button',{name:'Check Again'}));
 await waitFor(()=>expect(screen.getByRole('list',{name:'Agreement allowance history'})).toHaveTextContent('returned'));
 expect(api.post).toHaveBeenCalledTimes(2);
 expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
});

test('FF-14-R002 a refusal of the second ask never says the first did nothing, and the lesson is read again',async()=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 api.post.mockRejectedValueOnce(new Error('Network Error'));
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 await screen.findByRole('button',{name:'Check Again'});
 const reads=()=>api.get.mock.calls.filter(([url])=>url==='/lessons').length;const before=reads();
 api.post.mockRejectedValueOnce({response:{status:403,data:{detail:'You no longer reach this lesson.'}}});
 await userEvent.click(screen.getByRole('button',{name:'Check Again'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm whether this was returned. Check the lesson before you try again.');
 expect(screen.queryByText(/wasn’t returned|no longer reach/)).toBeNull();
 await waitFor(()=>expect(reads()).toBe(before+1));
});

test('FF-14-R002 a fraction of a unit is described as given back, not as a whole unit',async()=>{
 rows=lateRows({unit_quarters:1});mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 expect(screen.getByText(/used 0.25 units of Riley’s allowance\. Returning it puts it back/)).toBeVisible();
 expect(screen.queryByText(/puts the unit back/)).toBeNull();
});

test.each([[500],[503],[429],[408]])('FF-14-R002 status %s is an unconfirmed return, not a refusal',async status=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 api.post.mockRejectedValueOnce({response:{status,data:{detail:'Server words'}}});
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm this return');
 expect(screen.getByRole('button',{name:'Check Again'})).toBeEnabled();
});

test.each([[408],[429]])('FF-14-R002 a %s keeps the request, and the next press asks again with the same request id',async status=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 await userEvent.type(screen.getByLabelText('Reason (optional)'),'Snow day');
 api.post.mockRejectedValueOnce({response:{status,data:{detail:'Server words'}}});
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm this return. Check again. It won’t be returned twice.');
 expect(screen.queryByText('Server words')).toBeNull();
 expect(screen.getByLabelText('Reason (optional)')).toBeDisabled();
 api.post.mockImplementation(async()=>{rows=lateRows({state:'returned'});return{data:{id:base.id,allowance_state:'returned'}};});
 await userEvent.click(screen.getByRole('button',{name:'Check Again'}));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith('Unit returned'));
 expect(api.post).toHaveBeenCalledTimes(2);
 expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
 expect(api.post.mock.calls[0][1]).toEqual({request_id:expect.stringMatching(/^.{8,128}$/),reason:'Snow day'});
});

test('FF-14-R002 an answer that does not say returned is not reported as one',async()=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 api.post.mockResolvedValueOnce({data:{}});
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm this return');
 expect(toast.success).not.toHaveBeenCalled();
});

test('FF-14-R002 a refusal shows the server’s words, reads the lesson again and can be tried afresh',async()=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 const reads=()=>api.get.mock.calls.filter(([url])=>url==='/lessons').length;const before=reads();
 api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'lesson_allowance_not_returnable',effect:'not_recorded',message:'Nothing to return.'}}}});
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('Nothing to return.');
 await waitFor(()=>expect(reads()).toBe(before+1));
 api.post.mockResolvedValueOnce({data:{allowance_state:'returned'}});
 await userEvent.click(screen.getByRole('button',{name:'Return Unit'}));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
 expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
 expect(api.post.mock.calls[1][1].reason).toBeNull();
});

test('FF-14-R002 closing the return sends nothing',async()=>{
 rows=lateRows();mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 await userEvent.click(screen.getByRole('button',{name:'Close'}));
 expect(screen.queryByLabelText('Reason (optional)')).toBeNull();
 expect(screen.getByRole('button',{name:returnName})).toHaveFocus();
 expect(api.post).not.toHaveBeenCalled();
});
