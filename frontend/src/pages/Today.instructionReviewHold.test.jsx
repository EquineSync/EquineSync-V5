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
jest.mock('../components/CareWatch',()=>()=>null);jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {enqueueComplete,enqueueSkip,enqueueBulkComplete} from '../lib/taskSync';
import {toast} from 'sonner';
import Today from './Today';
// FF-08-R005 / C65: an unreviewed urgent change holds "done" on that horse's tasks (the server decides; Today asks first).
const tasks=[{id:'muck',category:'custom',title:'Muck out Comet',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['comet']},
             {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
let mine;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();
  mine=()=>Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:true,changes:[]}]}});
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{}}})
    :path==='/horses'?Promise.resolve({data:[{id:'comet',name:'Comet'}]})
    :path==='/care/instruction-reviews/mine'?mine():Promise.reject({response:{status:404}}));});
test('an urgent unreviewed change holds done on that horse only; skipping still records',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 expect(await screen.findByTestId('task-instruction-review-comet')).toHaveTextContent('Urgent');
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Care instructions for Comet changed urgently')));
 expect(enqueueComplete).not.toHaveBeenCalled();
 fireEvent.click(screen.getByTestId('complete-btn-gate'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledWith('gate',{outcome:'done',evidence_attachments:[]}));
 fireEvent.click(screen.getByTestId('skip-btn-muck'));
 await waitFor(()=>expect(enqueueSkip).toHaveBeenCalledTimes(1));
});
test('a bulk completion that includes a held horse is not sent',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Care instructions for Comet changed urgently')));
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
});
test('a routine change only flags the task, and where reviews are off nothing changes',async()=>{
 mine=()=>Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:false,changes:[]}]}});
 const view=await act(async () => render(<MemoryRouter><Today/></MemoryRouter>));
 expect(await screen.findByTestId('task-instruction-review-comet')).toHaveTextContent('Review version 2');
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledWith('muck',{outcome:'done',evidence_attachments:[]}));
 view.unmount();jest.clearAllMocks();
 mine=()=>Promise.reject({response:{status:404}});
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('complete-btn-muck');
 expect(screen.queryByTestId('task-instruction-review-comet')).not.toBeInTheDocument();
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
});
test('a change recorded or reviewed elsewhere shows when the page regains focus',async()=>{
 mine=()=>Promise.resolve({data:{items:[]}});
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('complete-btn-muck');
 expect(screen.queryByTestId('task-instruction-review-comet')).not.toBeInTheDocument();
 mine=()=>Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:3,urgent:true,changes:[]}]}});
 await act(async()=>{window.dispatchEvent(new Event('focus'));});
 expect(await screen.findByTestId('task-instruction-review-comet')).toHaveTextContent('Urgent');
 mine=()=>Promise.resolve({data:{items:[]}});   // reviewed on another device
 await act(async()=>{window.dispatchEvent(new Event('focus'));});
 await waitFor(()=>expect(screen.queryByTestId('task-instruction-review-comet')).not.toBeInTheDocument());
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
});
test('a completion the server refuses reloads the reviews and keeps the flag on that task',async()=>{
 mine=()=>Promise.resolve({data:{items:[]}});
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 fireEvent.click(await screen.findByTestId('complete-btn-muck'));   // nothing known yet: sent
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(1));
 const reads=()=>api.get.mock.calls.filter(([p])=>p==='/care/instruction-reviews/mine').length;
 const before=reads();
 mine=()=>Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:true,changes:[]}]}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'failed',task_id:'muck',kind:'single',errorStatus:409}]);});
 await waitFor(()=>expect(reads()).toBe(before+1));
 expect(await screen.findByTestId('task-instruction-review-comet')).toHaveTextContent('Urgent');
 await act(async()=>{mockSyncListener([{id:'q1',state:'failed',task_id:'muck',kind:'single',errorStatus:409}]);});
 expect(reads()).toBe(before+1);   // the same failure seen again reloads nothing
 // Reviewed and done again while the refusal is still listed: the new attempt shows as recorded, not open again.
 mine=()=>Promise.resolve({data:{items:[]}});
 await act(async()=>{window.dispatchEvent(new Event('focus'));});
 await waitFor(()=>expect(screen.queryByTestId('task-instruction-review-comet')).not.toBeInTheDocument());
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledTimes(2));
 await act(async()=>{mockSyncListener([{id:'q1',state:'failed',task_id:'muck',kind:'single',errorStatus:409},
                                       {id:'q2',state:'queued',task_id:'muck',kind:'single'}]);});
 await waitFor(()=>expect(screen.queryByTestId('complete-btn-muck')).not.toBeInTheDocument());
});
