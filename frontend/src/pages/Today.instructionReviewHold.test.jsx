import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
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
const other=(id,outcome,reason)=>{fireEvent.click(screen.getByTestId(`other-outcome-btn-${id}`));fireEvent.click(screen.getByTestId(`task-outcome-choice-${outcome}-${id}`));
 fireEvent.change(screen.getByTestId(`task-outcome-reason-${id}`),{target:{value:reason}});fireEvent.click(screen.getByTestId(`task-outcome-record-${id}`));};
const chooseAll=(ids,outcome='done')=>ids.forEach(id=>fireEvent.click(screen.getByTestId(`bulk-outcome-choice-${outcome}-${id}`)));
test('an urgent unreviewed change holds done on that horse only; skipping still records',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 expect(await screen.findByTestId('task-instruction-review-comet')).toHaveTextContent('Urgent');
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Care instructions for Comet changed urgently')));
 expect(enqueueComplete).not.toHaveBeenCalled();
 fireEvent.click(screen.getByTestId('complete-btn-gate'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledWith('gate',{outcome:'done',evidence_attachments:[]}));
 other('muck','skipped','Stall is being repaired');
 await waitFor(()=>expect(enqueueSkip).toHaveBeenCalledTimes(1));
});
test('Partly Done is held like Done, and an issue is not (C65: only outcomes that say the care was done)',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 other('muck','partial','Half the stall');
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Care instructions for Comet changed urgently')));
 expect(enqueueComplete).not.toHaveBeenCalled();
 fireEvent.change(screen.getByTestId('task-outcome-reason-muck'),{target:{value:'Wheelbarrow broke'}});
 fireEvent.click(screen.getByTestId('task-outcome-choice-issue-muck'));fireEvent.click(screen.getByTestId('task-outcome-record-muck'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledWith('muck',{outcome:'issue',payload_actual:{reason:'Wheelbarrow broke'},evidence_attachments:[]}));
});
test('a bulk completion that includes a held horse is not sent',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 chooseAll(['muck','gate']);
 fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Care instructions for Comet changed urgently')));
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
});
test('in bulk, a held horse\'s row recorded Not Done is sent with its reason: only Done and Partly Done are held',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 chooseAll(['muck'],'skipped');fireEvent.change(screen.getByTestId('bulk-outcome-reason-muck'),{target:{value:'Farrier in the stall'}});chooseAll(['gate']);
 fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));
 expect(enqueueBulkComplete.mock.calls[0][0]).toEqual([{task_id:'muck',outcome:'skipped',reason:'Farrier in the stall'},{task_id:'gate',outcome:'done',reason:''}]);
 expect(toast.error).not.toHaveBeenCalled();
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
// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a failed read of the held instructions is said on Today, with Try again.
// A completion is not held back (the server enforces the hold), but while the check could not run its words say it may
// still be refused; once the read answers they are as before.
const UNCHECKED="Sent. Held instructions couldn't be checked, so this may still be refused.";
test('a failed read of held instructions says so, and a completion says it may still be refused',async()=>{
 let calls=0;let release;
 mine=()=>(++calls===1?Promise.reject({response:{status:500}}):new Promise(resolve=>{release=resolve;}));
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 const line=await screen.findByTestId('instruction-reviews-unchecked');
 expect(line).toHaveTextContent('Held instructions could not be checked.');
 fireEvent.click(screen.getByTestId('complete-btn-gate'));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith(`Check gate: ${UNCHECKED}`,expect.anything()));
 expect(enqueueComplete).toHaveBeenCalledWith('gate',{outcome:'done',evidence_attachments:[]});
 fireEvent.click(within(line).getByRole('button',{name:'Try again'}));
 expect(within(screen.getByTestId('instruction-reviews-unchecked')).getByRole('button',{name:'Trying again…'})).toBeDisabled();
 await act(async()=>{release({data:{items:[]}});});
 await waitFor(()=>expect(screen.queryByTestId('instruction-reviews-unchecked')).not.toBeInTheDocument());
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith('Muck out Comet: completion saved for synchronization',expect.anything()));
});
// CodeRabbit (#1699, at 087c760a): on main an unreadable answer cleared the hold. Here the hold stands, and the page
// says the check could not run, so an old hold is never left blocking with no way to read again.
test('a later answer that cannot be read keeps the last one and says so: the hold stands, with Try again',async()=>{
 let calls=0;
 mine=()=>(++calls===1?Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:true,changes:[]}]}})
   :calls===2?Promise.resolve({data:{}}):Promise.resolve({data:{items:[]}}));
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 await act(async()=>{window.dispatchEvent(new Event('focus'));});   // the page reads the reviews again
 await waitFor(()=>expect(calls).toBe(2));
 const line=await screen.findByTestId('instruction-reviews-unchecked');   // the second answer could not be read
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Care instructions for Comet changed urgently')));
 expect(enqueueComplete).not.toHaveBeenCalled();
 // Try again reads an answer with nothing held: the hold and the line both go.
 fireEvent.click(within(line).getByRole('button',{name:'Try again'}));
 await waitFor(()=>expect(screen.queryByTestId('instruction-reviews-unchecked')).not.toBeInTheDocument());
 expect(screen.queryByTestId('task-instruction-review-comet')).not.toBeInTheDocument();
});
test('Try again after an unreadable answer is not left waiting when that read fails',async()=>{
 let calls=0;
 mine=()=>(++calls===1?Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:true,changes:[]}]}})
   :calls===2?Promise.resolve({data:{}}):Promise.reject({response:{status:500}}));
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 await act(async()=>{window.dispatchEvent(new Event('focus'));});
 const line=await screen.findByTestId('instruction-reviews-unchecked');
 fireEvent.click(within(line).getByRole('button',{name:'Try again'}));
 await waitFor(()=>expect(calls).toBe(3));
 await waitFor(()=>expect(within(screen.getByTestId('instruction-reviews-unchecked')).getByRole('button',{name:'Try again'})).toBeEnabled());
 expect(screen.getByTestId('task-instruction-review-comet')).toBeInTheDocument();   // the hold still stands
});
// FF-01-R006 (R006-1c-4), C3, the lead's choice B (29 Nov 2026): "So a failed later read must never lift a hold a person
// could see before: the safe direction is to keep the last known hold. Today says "couldn't be checked" with Try again
// and keeps the old hold (your separate flag, read only by Today)".
test.each([[500],[403]])('a later read of held instructions that fails (%s) is said with Try again, and the old hold still stands',async(status)=>{
 let calls=0;let release;
 mine=()=>(++calls===1?Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:true,changes:[]}]}})
   :calls===2?Promise.reject({response:{status}}):new Promise(resolve=>{release=resolve;}));
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('task-instruction-review-comet');
 expect(screen.queryByTestId('instruction-reviews-unchecked')).not.toBeInTheDocument();
 // The page reads the reviews again, and that read fails.
 await act(async()=>{window.dispatchEvent(new Event('focus'));});
 await waitFor(()=>expect(calls).toBe(2));
 const line=await screen.findByTestId('instruction-reviews-unchecked');
 expect(line).toHaveTextContent('Held instructions could not be checked.');
 fireEvent.click(screen.getByTestId('complete-btn-muck'));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith('Care instructions for Comet changed urgently. Review the change before marking this task done.'));
 expect(enqueueComplete).not.toHaveBeenCalled();
 // A task no hold covers is sent, in the unchecked words.
 fireEvent.click(screen.getByTestId('complete-btn-gate'));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith(`Check gate: ${UNCHECKED}`,expect.anything()));
 fireEvent.click(within(line).getByRole('button',{name:'Try again'}));
 expect(within(screen.getByTestId('instruction-reviews-unchecked')).getByRole('button',{name:'Trying again…'})).toBeDisabled();
 // The next answer holds nothing.
 await act(async()=>{release({data:{items:[]}});});
 await waitFor(()=>expect(screen.queryByTestId('instruction-reviews-unchecked')).not.toBeInTheDocument());
 expect(screen.queryByTestId('task-instruction-review-comet')).not.toBeInTheDocument();
});
test('a bulk completion sent while held instructions could not be checked says they may still be refused',async()=>{
 mine=()=>Promise.reject({response:{status:500}});
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });
 await screen.findByTestId('instruction-reviews-unchecked');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 chooseAll(['muck','gate']);
 fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
 await waitFor(()=>expect(toast.success).toHaveBeenCalledWith("2 completions sent. Held instructions couldn't be checked, so these may still be refused.",expect.anything()));
});
