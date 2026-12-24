import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
let mockSyncListener=null;
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{mockSyncListener=fn;fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>({__esModule:true,default:()=>null,restrictionText:()=>'no turnout'}));jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);jest.mock('../components/RehabReviewItems',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {enqueueComplete,enqueueBulkComplete} from '../lib/taskSync';
import {toast} from 'sonner';
import Today from './Today';
// FF-10-R007 slice 2: a rehab session with limits in force records what was done, so bulk completion leaves it to be
// logged on its own; with no limits (the lane off) bulk completion is as before.
const limits={task:{minutes:10},stall_rest:[{horse_id:'comet',order_id:'sro1',version:1,restrictions:{turnout:'none'}}]};
let tasks;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{}}})
    :path==='/horses'?Promise.resolve({data:[{id:'comet',name:'Comet'}]}):Promise.reject({response:{status:404}}));});
const bulk=async(walk={outcome:'done'})=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('complete-btn-walk');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 fireEvent.click(screen.getByTestId(`bulk-outcome-choice-${walk.outcome}-walk`));
 if(walk.reason)fireEvent.change(screen.getByTestId('bulk-outcome-reason-walk'),{target:{value:walk.reason}});
 fireEvent.click(screen.getByTestId('bulk-outcome-choice-done-gate'));
 await act(async()=>{fireEvent.click(screen.getByTestId('bulk-complete-confirm'));});
};
test('a bulk completion that includes a rehab session with limits is not sent',async()=>{
 tasks=[{id:'walk',category:'rehab',title:'Walk Comet',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['comet'],current_limits:limits},
        {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
 await bulk();
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith('Log Walk Comet (Comet) on its own, so what was done is recorded.'));
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
});
test('a rehab session with limits recorded Partly Done in bulk is not sent either: what was done is logged on its own',async()=>{
 tasks=[{id:'walk',category:'rehab',title:'Walk Comet',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['comet'],current_limits:limits},
        {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
 await bulk({outcome:'partial',reason:'Stopped early'});
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith('Log Walk Comet (Comet) on its own, so what was done is recorded.'));
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
});
test('a rehab session with limits recorded Not Done goes in bulk, with its reason: nothing was done to log',async()=>{
 tasks=[{id:'walk',category:'rehab',title:'Walk Comet',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['comet'],current_limits:limits},
        {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
 await bulk({outcome:'skipped',reason:'Vet said rest today'});
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));
 expect(enqueueBulkComplete.mock.calls[0][0]).toEqual([{task_id:'walk',outcome:'skipped',reason:'Vet said rest today'},{task_id:'gate',outcome:'done',reason:''}]);
 expect(toast.error).not.toHaveBeenCalled();
});
test('with no limits in force a rehab session completes in bulk as before',async()=>{
 tasks=[{id:'walk',category:'rehab',title:'Walk Comet',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['comet']},
        {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
 await bulk();
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));
 expect(enqueueComplete).not.toHaveBeenCalled();
});
test('a turnout task with stall-rest limits still completes in bulk',async()=>{
 tasks=[{id:'walk',category:'turnout_out',title:'Turn out Comet',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['comet'],
         current_limits:{task:null,stall_rest:limits.stall_rest}},
        {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
 await bulk();
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));
 expect(toast.error).not.toHaveBeenCalled();
});
