import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(async()=> 'queued'),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>({__esModule:true,default:()=>null,restrictionText:()=>'no turnout'}));jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);jest.mock('../components/RehabReviewItems',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {enqueueComplete,enqueueSkip,enqueueBulkComplete} from '../lib/taskSync';
import {toast} from 'sonner';
import {resetDoseOutcomeRules} from '../lib/doseOutcomes';
import Today from './Today';
// FF-10-R003 / C58: where dose outcomes are on, a dose says the amount actually given, so Today never records one
// (single or bulk) and sends the person to the Medications screen; off, Today completes doses as before.
const tasks=[{id:'bute',category:'medication',title:'Bute',status:'due',scheduled_at:'2026-11-11T08:00:00Z',linked_horse_ids:['comet']},
             {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-11-11T08:00:00Z'}];
const RULES={outcomes:[{outcome:'done',word:'administered',amount:true,reason:false}],amount_pattern:'^x$',clock_skew_seconds:300};
const show=async(on)=>{
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{}}})
    :path==='/horses'?Promise.resolve({data:[{id:'comet',name:'Comet'}]})
    :path==='/care/dose-outcomes'&&on==='down'?Promise.reject(new Error('offline'))
    :path==='/care/dose-outcomes'&&on?Promise.resolve({data:RULES}):Promise.reject({response:{status:404}}));
  await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});
  await screen.findByTestId('complete-btn-bute');
};
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();window.localStorage.clear();resetDoseOutcomeRules();});
test('on, a dose is never completed from Today',async()=>{
  await show(true);
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-bute'));});
  expect(toast.error).toHaveBeenCalledWith('Record doses on the Medications screen, with the amount actually given.');
  expect(enqueueComplete).not.toHaveBeenCalled();
});
test('on, a bulk completion that includes a dose is not sent',async()=>{
  await show(true);
  fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
  ['bute','gate'].forEach(id=>fireEvent.click(screen.getByTestId(`bulk-outcome-choice-done-${id}`)));
  await act(async()=>{fireEvent.click(screen.getByTestId('bulk-complete-confirm'));});
  expect(toast.error).toHaveBeenCalledWith('Record doses on the Medications screen, with the amount actually given.');
  expect(enqueueBulkComplete).not.toHaveBeenCalled();
});
test('off, Today completes a dose as before',async()=>{
  await show(false);
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-bute'));});
  await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
});
test('a page with no dose never asks whether dose outcomes are on',async()=>{
  await show(true);
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-gate'));});
  await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
  expect(api.get).not.toHaveBeenCalledWith('/care/dose-outcomes');
});
test('on, a dose is not recorded as not done from Today either, even with a reason',async()=>{
  await show(true);
  fireEvent.click(screen.getByTestId('other-outcome-btn-bute'));fireEvent.click(screen.getByTestId('task-outcome-choice-skipped-bute'));
  fireEvent.change(screen.getByTestId('task-outcome-reason-bute'),{target:{value:'Horse was out'}});
  await act(async()=>{fireEvent.click(screen.getByTestId('task-outcome-record-bute'));});
  expect(toast.error).toHaveBeenCalledWith('Record doses on the Medications screen, with the amount actually given.');
  expect(enqueueSkip).not.toHaveBeenCalled();
});
test('with no answer and nothing kept, Today records a dose as before (the switch is off everywhere it was never seen on)',async()=>{
  await show('down');
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-bute'));});
  await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
});
test('with no answer but rules kept from an on answer, Today leaves a dose to the Medications screen',async()=>{
  window.localStorage.setItem('equinesync.doseOutcomes',JSON.stringify({state:'on',rules:RULES}));
  await show('down');
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-bute'));});
  expect(toast.error).toHaveBeenCalledWith('Record doses on the Medications screen, with the amount actually given.');
  expect(enqueueComplete).not.toHaveBeenCalled();
});
test('an off answer forgets rules kept from before',async()=>{
  window.localStorage.setItem('equinesync.doseOutcomes',JSON.stringify({state:'on',rules:RULES}));
  await show(false);
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-bute'));});
  await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
  expect(window.localStorage.getItem('equinesync.doseOutcomes')).toBeNull();
});
test('a double tap while the answer is awaited records one dose',async()=>{
  await show(false);
  await act(async()=>{fireEvent.click(screen.getByTestId('complete-btn-bute'));fireEvent.click(screen.getByTestId('complete-btn-bute'));});
  await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
});
