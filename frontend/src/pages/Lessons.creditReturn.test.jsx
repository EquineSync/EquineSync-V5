import React from 'react';
import { render,screen,waitFor,within } from '@testing-library/react';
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
jest.mock('../components/QuickAddSheet',()=>()=>null);
jest.mock('../hooks/useProtectedDraft',()=>({__esModule:true,default:()=>({ready:true,status:'ready',
  preserve:async()=>true,complete:async()=>true,guardLeave:f=>f()})}));
import {api} from '../lib/api';
import {useAuth} from '../context/AuthContext';
import {toast} from 'sonner';
import Lessons from './Lessons';

// FF-14-R007-b: a family's late cancel used a package credit (no agreement unit covered it), and the trainer gives it
// back from the lesson with the same return action as a unit. The list's completion_state says the credit is this
// lesson's, not returned and not held (the server checks the purchase), so only then is it offered.
const base={id:'l1',rider_id:'r1',rider_name:'Riley',trainer_id:'t1',start_time:'2026-10-19T10:00:00',duration_min:45,status:'scheduled',completed:false};
const used={delivery:'not_recorded',allocation:'used_by_late_cancel'};
const creditRow=changes=>({...base,cancelled:true,status:'cancelled',cancel_late:true,package_allocation_state:'late_cancel',
  package_credit_purchase_id:'p1',package_credit_event_id:'p1-event',completion_state:used,...changes});
const returnedRow=()=>creditRow({package_allocation_state:'returned',completion_state:{delivery:'not_recorded',allocation:'not_used'}});
let rows;
function loads(){api.get.mockImplementation(async(url)=>{
  if(url.startsWith('/editor-sources/'))return{data:{source_version:'current-reviewed-lesson',review:[]}};
  if(url==='/lessons')return{data:rows};
  if(url==='/riders')return{data:[{id:'r1',full_name:'Riley',minor_status:'adult'}]};
  return{data:[]};
});}
const mount=()=>render(<MemoryRouter><Lessons/></MemoryRouter>);
const returnName='Return Credit for Riley';
const SENTENCE='This late cancel used one of Riley’s package credits. Returning it gives it back to that package. If the '
  +'package’s credits have already expired, it follows the package’s expiry terms instead. It can’t be undone here.';
const reads=()=>api.get.mock.calls.filter(([url])=>url==='/lessons').length;
beforeEach(()=>{jest.clearAllMocks();rows=[creditRow()];useAuth.mockReturnValue({user:{id:'t1',role:'trainer',barn_id:'b1'}});loads();});

test('FF-14-R007-b a trainer returns a late cancel’s package credit once, and the lesson is read again',async()=>{
 mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 expect(screen.getByText(SENTENCE)).toBeVisible();
 expect(within(screen.getByTestId('lesson-credit-return-l1')).queryByText(/allowance|unit/i)).toBeNull();
 expect(api.post).not.toHaveBeenCalled();
 await userEvent.type(screen.getByLabelText('Reason (optional)'),'  Family emergency ');
 api.post.mockImplementation(async()=>{rows=[returnedRow()];return{data:{id:base.id,package_allocation_state:'returned'}};});
 await userEvent.click(screen.getByRole('button',{name:'Return Credit'}));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith('Credit returned'));
 expect(api.post).toHaveBeenCalledTimes(1);
 const [path,body]=api.post.mock.calls[0];
 expect(path).toBe('/lessons/l1/allowance-return');
 expect(body).toEqual({request_id:expect.stringMatching(/^.{8,128}$/),reason:'Family emergency'});
 await waitFor(()=>expect(screen.queryByRole('button',{name:/Return Credit/})).toBeNull());
});

test.each([
 ['a credit the server holds for review',{completion_state:{delivery:'not_recorded',allocation:'review_required'}},'trainer'],
 ['a credit already returned',{package_allocation_state:'returned',completion_state:{delivery:'not_recorded',allocation:'not_used'}},'trainer'],
 ['a late cancel that used no credit',{package_allocation_state:null,package_allocation_reason:'late_cancel_review',
   completion_state:{delivery:'not_recorded',allocation:'not_used'}},'trainer'],
 ['a lesson whose stored state says used but the list does not',{completion_state:{delivery:'not_recorded',allocation:'not_used'}},'trainer'],
 ['a manager',{},'barn_manager'],
])('FF-14-R007-b %s offers no credit return',async(_name,changes,role)=>{
 useAuth.mockReturnValue({user:{id:'t1',role,barn_id:'b1'}});rows=[creditRow(changes)];mount();
 expect(await screen.findByTestId('lesson-l1')).toBeVisible();
 expect(screen.queryByRole('button',{name:/Return Credit/})).toBeNull();
});

test('FF-14-R007-b a late cancel an agreement unit covered offers the unit’s return, never a credit’s',async()=>{
 rows=[{...base,cancelled:true,status:'cancelled',cancel_late:true,allowance_state:'used',completion_state:used,
   allowance_uses:[{id:'use-1',lesson_id:base.id,agreement_id:'a1',version:1,kind:'late_cancel',unit_quarters:4,state:'used'}]}];
 mount();
 expect(await screen.findByRole('button',{name:'Return Unit for Riley'})).toBeVisible();
 expect(screen.queryByRole('button',{name:/Return Credit/})).toBeNull();
});

test('FF-14-R007-b an answer that says a unit was returned is not taken as the credit returned',async()=>{
 mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 api.post.mockResolvedValueOnce({data:{id:base.id,allowance_state:'returned'}});
 await userEvent.click(screen.getByRole('button',{name:'Return Credit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm this return. Check again. It won’t be returned twice.');
 expect(toast.success).not.toHaveBeenCalled();
});

test('FF-14-R007-b a lost answer is checked with the same request, never sent as a second return',async()=>{
 mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 await userEvent.type(screen.getByLabelText('Reason (optional)'),'Snow day');
 api.post.mockRejectedValueOnce(new Error('Network Error'));
 await userEvent.click(screen.getByRole('button',{name:'Return Credit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('We couldn’t confirm this return. Check again. It won’t be returned twice.');
 expect(screen.getByLabelText('Reason (optional)')).toBeDisabled();
 api.post.mockImplementation(async()=>{rows=[returnedRow()];return{data:{id:base.id,package_allocation_state:'returned'}};});
 await userEvent.click(screen.getByRole('button',{name:'Check Again'}));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith('Credit returned'));
 expect(api.post).toHaveBeenCalledTimes(2);
 expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
});

test('FF-14-R007-b a refusal shows the server’s words, reads the lesson again and can be tried afresh',async()=>{
 mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 const before=reads();
 api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'lesson_package_review_required',effect:'not_recorded',
   message:'Credit not returned. This lesson’s package needs review first.'}}}});
 await userEvent.click(screen.getByRole('button',{name:'Return Credit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('Credit not returned. This lesson’s package needs review first.');
 await waitFor(()=>expect(reads()).toBe(before+1));
 api.post.mockResolvedValueOnce({data:{package_allocation_state:'returned'}});
 await userEvent.click(screen.getByRole('button',{name:'Return Credit'}));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
 expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test('FF-14-R007-b a refusal with no words of its own says the credit was not returned',async()=>{
 mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 api.post.mockRejectedValueOnce({response:{status:409,data:{}}});
 await userEvent.click(screen.getByRole('button',{name:'Return Credit'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('The credit wasn’t returned.');
 expect(screen.queryByText(/unit wasn’t/)).toBeNull();
});

test('FF-14-R007-b closing the credit return sends nothing',async()=>{
 mount();
 await userEvent.click(await screen.findByRole('button',{name:returnName}));
 await userEvent.click(screen.getByRole('button',{name:'Close'}));
 expect(screen.queryByLabelText('Reason (optional)')).toBeNull();
 expect(screen.getByRole('button',{name:returnName})).toHaveFocus();
 expect(api.post).not.toHaveBeenCalled();
});
