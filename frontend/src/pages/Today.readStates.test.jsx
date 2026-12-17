// FF-01-R006 (R006-1b), the lead (23 Nov 2026): Today's own task read. A failed or refused read is said, never an empty
// day or "All 0"; an answer without its groups is unreadable, never a crash; a failed refresh keeps the tasks, marked as
// possibly out of date. The chip reads "All: Unavailable" until the first answer. The cards are given the barn's zone
// from this read; without it they fall back to the viewer's clock.
import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
let mockSyncListener=null;
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{mockSyncListener=fn;fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>()=>null);jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);
// The card stands in for all four: a mount starts its own read, and it displays Today's zone.
const mockCardMount = jest.fn();
jest.mock('../components/ScheduleConflictsCard', () => function ScheduleConflictsCard(props) {
 const React = require('react');
 React.useEffect(() => { mockCardMount(); }, []);
 return React.createElement('div', {'data-testid': 'card-zone'}, props.timezone || 'no zone');
});
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
// The badge stands in for the list's as-of: it shows whether Today has a time to give it, and whether Today tells it a
// read is out (the real badge is then disabled and spinning).
jest.mock('../components/today/LastSyncedBadge',()=>(props)=>require('react').createElement('span',{'data-testid':'last-synced','data-refreshing':props.refreshing?'yes':'no'},props.at?'synced':'never synced'));
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {sealRecovery} from '../lib/recoveryLifecycle';
import Today from './Today';

const tasks=[{id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
const answer={data:{groups:{due_now:tasks},counts:{},timezone:'America/Denver'}};
let today;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();
  today=()=>Promise.resolve(answer);
  api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:[]})
    :Promise.reject({response:{status:404}}));});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});};

test('a failed first read says so with Try again; the chip is Unavailable, never All 0',async()=>{
 let calls=0;
 today=()=>(++calls===1?Promise.reject({response:{status:500}}):Promise.resolve(answer));
 await show();
 expect(screen.getByTestId('today-tasks-read-failed'))
   .toHaveTextContent("Today's tasks could not be loaded. Check your connection before assuming there are none.");
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
 expect(screen.queryByText('All caught up.')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toHaveTextContent('no zone');   // no barn zone read: the viewer's clock
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(await screen.findByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All 1');
 expect(screen.queryByTestId('today-tasks-read-failed')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toHaveTextContent('America/Denver');
});

test('a refused read says so in neutral words, and the chip is Unavailable',async()=>{
 today=()=>Promise.reject({response:{status:403}});
 await show();
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
});

test.each([[{}],[{groups:[]}],['<html>'],[{groups:{due_now:{}}}],[{groups:{due_now:[null]}}]])('an answer without its groups (%p) is unreadable, never a crash',async(data)=>{
 today=()=>Promise.resolve({data});
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
});

test('a failed refresh keeps the tasks, marked as possibly out of date',async()=>{
 await show();
 expect(await screen.findByTestId('complete-btn-gate')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:500}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});   // a sync reloads Today
 expect(await screen.findByTestId('today-tasks-read-stale'))
   .toHaveTextContent("Today's tasks could not be refreshed, so this list may be out of date.");
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All 1');
});

// Review round 1.
test('an older refresh that fails after a newer one answered never marks the fresh tasks out of date',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 let rejectOlder;
 today=()=>new Promise((_resolve,reject)=>{rejectOlder=reject;});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});   // the older refresh
 today=()=>Promise.resolve(answer);
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});   // the newer one answers
 await act(async()=>{rejectOlder({response:{status:500}});});
 expect(screen.queryByTestId('today-tasks-read-stale')).not.toBeInTheDocument();
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
});

test('a refused refresh removes the tasks and says so, and the list no longer has a time',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 expect(screen.getByTestId('last-synced')).toHaveTextContent(/^synced$/);
 today=()=>Promise.reject({response:{status:403}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
 expect(screen.getByTestId('last-synced')).toHaveTextContent('never synced');
});

test('while the first read is on its way, the chip is Unavailable too',async()=>{
 today=()=>new Promise(()=>{});
 await show();
 expect(screen.getByText('Composing today…')).toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
});

// CodeRabbit (#1699).
test('a refused refresh also ends bulk mode, so nothing can be sent for tasks no longer shown',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 expect(screen.getByTestId('bulk-action-bar')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:403}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 await screen.findByTestId('today-tasks-read-refused');
 expect(screen.queryByTestId('bulk-action-bar')).not.toBeInTheDocument();
});

// CodeRabbit (#1699), second pass.
test('tasks without their own ids are unreadable, never one task for two',async()=>{
 today=()=>Promise.resolve({data:{groups:{due_now:[{title:'A',category:'custom'},{title:'B',category:'custom'}]}}});
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
});

test('a horses answer in the wrong shape is a failed read: tasks are never shown against the wrong horses',async()=>{
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:[null]})
   :Promise.reject({response:{status:404}}));
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

test('horses that are not records are unreadable, though nothing would throw',async()=>{
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:['Comet']})
   :Promise.reject({response:{status:404}}));
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

// CodeRabbit (#1699), third pass: a task's shown fields in their own shape, and a horses answer that is a list.
test.each([[{title:{}}],[{assignee_role:{}}],[{category:'__proto__'}],[{status:'constructor'}],[{scheduled_at:{}}]])(
 'a task whose shown field is in the wrong shape (%p) is unreadable, never a crash',async(bad)=>{
 today=()=>Promise.resolve({data:{groups:{due_now:[{...tasks[0],...bad}]},counts:{}}});
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
});

test('a horses answer of null is unreadable, never an empty barn',async()=>{
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:null})
   :Promise.reject({response:{status:404}}));
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
});

// CodeRabbit (#1699), fourth pass.
test.each([[{linked_horse_ids:{}}],[{linked_horse_ids:[7]}]])('a task whose horses are not a list of ids (%p) is unreadable, never a crash',async(bad)=>{
 today=()=>Promise.resolve({data:{groups:{due_now:[{...tasks[0],...bad}]},counts:{}}});
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
});

test('a refusal from either read wins over the other failing: the tasks are removed, never kept as stale',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:500}});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.reject({response:{status:403}})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-refused')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

// CodeRabbit (#1699), fifth pass: a refusal does not wait for the other read, which has no timeout of its own.
test('a refused task read is applied at once, without waiting for the horses read',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:403}});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise(()=>{})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-refused')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
 expect(screen.getByTestId('last-synced')).toHaveTextContent('never synced');
});

test('a refused horses read is applied at once, without waiting for the task read',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>new Promise(()=>{});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.reject({response:{status:403}})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-refused')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

// The second independent review (at 89fa8577).
test('a failed refresh is said at once, and a refusal that arrives later from the other read still wins',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:500}});
 let refuse;
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise((_resolve,reject)=>{refuse=reject;})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 // The 500 is said without waiting for the horses read: the tasks stay, marked as possibly out of date.
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();
 await act(async()=>{refuse({response:{status:403}});});
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

test('a refusal from an older read is ignored once a newer read has answered',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 let refuseOlder;
 today=()=>new Promise((_resolve,reject)=>{refuseOlder=reject;});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});   // the older refresh
 today=()=>Promise.resolve(answer);
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});   // the newer one answers
 await act(async()=>{refuseOlder({response:{status:403}});});
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
});

// CodeRabbit's summary (#1699, at 89fa8577): a failure is said as it arrives too, never held behind the other read.
test('a failed first read is said at once, with Try again, even while the other read is still out',async()=>{
 today=()=>Promise.reject({response:{status:500}});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise(()=>{})
   :Promise.reject({response:{status:404}}));
 await show();
 const said=screen.getByTestId('today-tasks-read-failed');
 expect(said).toHaveTextContent("Today's tasks could not be loaded.");
 expect(said.querySelector('button')).toHaveTextContent('Try again');
 expect(said.querySelector('button')).toBeEnabled();
 expect(screen.queryByText('Composing today…')).not.toBeInTheDocument();
});

// The narrow re-check of 205476d0.
test('a day that cannot be read is said at once, even while the horses read is still out',async()=>{
 today=()=>Promise.resolve({data:{}});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise(()=>{})
   :Promise.reject({response:{status:404}}));
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.queryByText('Composing today…')).not.toBeInTheDocument();
});

test('a horses answer that cannot be read is said at once, even while the task read is still out',async()=>{
 today=()=>new Promise(()=>{});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:'<html>'})
   :Promise.reject({response:{status:404}}));
 await show();
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.queryByText('Composing today…')).not.toBeInTheDocument();
});

test('a late refusal from an older read is ignored: its other read had failed, and a newer read has answered',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 let refuseOlderHorses;
 today=()=>Promise.reject({response:{status:500}});
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise((_resolve,reject)=>{refuseOlderHorses=reject;})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});   // the older refresh: its tasks fail
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();
 today=()=>Promise.resolve(answer);
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:[]})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});   // the newer one answers
 expect(screen.queryByTestId('today-tasks-read-stale')).not.toBeInTheDocument();
 await act(async()=>{refuseOlderHorses({response:{status:403}});});
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
});

// The lead (24 Nov 2026, 00:02Z): a 401 means the sign-in has ended. The tasks are removed, as on a refusal, and one line
// says to sign in again.
test('a 401 on the first read says to sign in again, never "could not be loaded"',async()=>{
 today=()=>Promise.reject({response:{status:401}});
 await show();
 expect(screen.getByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
 expect(screen.queryByTestId('today-tasks-read-failed')).not.toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
});

test('a 401 on a refresh removes the tasks, ends bulk mode, and says to sign in again',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 expect(screen.getByTestId('bulk-action-bar')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:401}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-stale')).not.toBeInTheDocument();
 expect(screen.queryByTestId('bulk-action-bar')).not.toBeInTheDocument();
 expect(screen.getByTestId('bulk-mode-toggle')).toHaveTextContent(/^Bulk$/);   // bulk mode itself is off
 expect(screen.getByTestId('last-synced')).toHaveTextContent('never synced');
});

test('a 401 from the horses read ends the display too, even after the task read failed',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:500}});
 let end;
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise((_resolve,reject)=>{end=reject;})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();   // the 500 keeps the tasks, marked
 await act(async()=>{end({response:{status:401}});});
 expect(screen.getByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

test("a 401 does not trip the task list's boundary: nothing is reported as undrawable",async()=>{
 const logged=jest.spyOn(console,'error').mockImplementation(()=>{});
 await show();
 await screen.findByTestId('complete-btn-gate');   // the list is drawn, inside its boundary
 today=()=>Promise.reject({response:{status:401}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-boundary-read-failed')).not.toBeInTheDocument();
 expect(logged.mock.calls.filter(([first])=>typeof first==='string'&&first.endsWith('could not be shown'))).toHaveLength(0);
 logged.mockRestore();
});

// CodeRabbit (#1699, at 61caaa4c) and the independent check: an ended sign-in wins over a refusal, in either order.
test('a 401 that arrives after the other read was refused still says to sign in again',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:403}});
 let end;
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise((_resolve,reject)=>{end=reject;})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 await act(async()=>{end({response:{status:401}});});
 expect(screen.getByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
});

test('a 403 that arrives after a 401 does not replace the sign-in line',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 let refuse;
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise((_resolve,reject)=>{refuse=reject;})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(screen.getByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 await act(async()=>{refuse({response:{status:403}});});
 expect(screen.getByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
});

// The cards read once, so their rows would outlast Today's own 401. While the sign-in has ended they are off the page,
// and they read afresh when an answer returns.
test("a 401 on Today's own read takes the cards off the page too, and they return with the next answer",async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:401}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 expect(screen.queryByTestId('card-zone')).not.toBeInTheDocument();
 today=()=>Promise.resolve(answer);
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});
 expect(await screen.findByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

test('a refused or failed read of the day leaves the cards on the page',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:403}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-refused')).toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:500}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-failed')).toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

test('a 500 that arrives after a refusal does not replace it: the tasks stay removed, in the words of the refusal',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:403}});
 let fail;
 api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?new Promise((_resolve,reject)=>{fail=reject;})
   :Promise.reject({response:{status:404}}));
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 await act(async()=>{fail({response:{status:500}});});
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-failed')).not.toBeInTheDocument();
});

// CodeRabbit (#1699, at bc780f9b): once the sign-in has ended, a read that only fails says nothing about it. The line
// and the cards' absence stay until a read is answered or refused: the server refuses (403) only a session it accepted
// (backend/core/auth.py answers 401 for every failed authentication), so "Sign in again" would then be untrue.
test('after a 401, a read that fails keeps the sign-in line, and the cards stay off the page',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:500}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});
 expect(screen.getByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
 expect(screen.queryByTestId('today-tasks-read-failed')).not.toBeInTheDocument();
 expect(screen.queryByTestId('card-zone')).not.toBeInTheDocument();
});

test('after a 401, a refusal replaces the sign-in line: a session the server accepted was refused, and the cards return',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:403}});
 await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'},
                                       {id:'q2',state:'synced',task_id:'y',kind:'single'}]);});
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

async function signedOutToday() {
 today = () => Promise.reject({response: {status: 401}});
 await show();
 expect(screen.getByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
}

function holdTodayReads() {
 const pending = {};
 api.get.mockImplementation(path => {
  if (path !== '/tasks/today' && path !== '/horses') return Promise.reject({response: {status: 404}});
  return new Promise((resolve, reject) => { pending[path] = {resolve, reject}; });
 });
 return pending;
}

test.each([
 ['/tasks/today', true], ['/tasks/today', false], ['/horses', true], ['/horses', false],
])('after a 401, a readable %s and a 404 show the refusal without cards (answer first: %s)', async (path, answerFirst) => {
 await signedOutToday();
 const pending = holdTodayReads();
 for (const reload of [1, 2]) {
  await nextRead(reload);
  const other = path === '/tasks/today' ? '/horses' : '/tasks/today';
  const accept = () => pending[path].resolve(path === '/tasks/today' ? answer : {data: []});
  const refuse = () => pending[other].reject({response: {status: 404}});
  await act(async () => { (answerFirst ? accept : refuse)(); });
  expect(screen.queryByTestId('card-zone')).toBeNull();
  if (reload === 1) expect(screen.getByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
  await act(async () => { (answerFirst ? refuse : accept)(); });
  expect(screen.queryByTestId('today-tasks-read-refused')?.textContent ?? '').toContain("Today's tasks aren't available to you.");
  expect(screen.queryByTestId('today-tasks-read-signed-out')).toBeNull();
  expect(screen.queryByTestId('complete-btn-gate')).toBeNull();
  expect(screen.queryByTestId('card-zone')).toBeNull();
  expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
 }

 await nextRead(3);
 await act(async () => { pending['/tasks/today'].resolve(answer); pending['/horses'].resolve({data: []}); });
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toHaveTextContent('America/Denver');
});

test.each(['404', 'server failure', 'unreadable'])('after a 401, a 404 paired with %s keeps the sign-in line', async otherResult => {
 await signedOutToday();
 const pending = holdTodayReads();
 await nextRead(1);
 await act(async () => { pending['/tasks/today'].reject({response: {status: 404}}); });
 await act(async () => {
  if (otherResult === 'unreadable') pending['/horses'].resolve({data: [null]});
  else pending['/horses'].reject({response: {status: otherResult === '404' ? 404 : 500}});
 });
 expect(screen.getByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
 expect(screen.queryByTestId('today-tasks-read-refused')).toBeNull();
 expect(screen.queryByTestId('card-zone')).toBeNull();
});

test.each([[500, 404], [404, 500]])('after mixed refusal a %i then %i keeps the cards off until an explicit 403', async (first, last) => {
 await signedOutToday();
 const pending = holdTodayReads();
 await nextRead(1);
 await act(async () => { pending['/tasks/today'].reject({response: {status: 404}}); pending['/horses'].resolve({data: []}); });
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 const mounts = mockCardMount.mock.calls.length;
 await nextRead(2);
 await act(async () => { pending['/tasks/today'].reject({response: {status: first}}); });
 expect(mockCardMount).toHaveBeenCalledTimes(mounts);
 expect(screen.queryByTestId('card-zone')).toBeNull();
 await act(async () => { pending['/horses'].reject({response: {status: last}}); });
 expect(mockCardMount).toHaveBeenCalledTimes(mounts);
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('complete-btn-gate')).toBeNull();
 await nextRead(3);
 await act(async () => { pending['/tasks/today'].reject({response: {status: 404}}); });
 expect(mockCardMount).toHaveBeenCalledTimes(mounts);
 await act(async () => { pending['/horses'].reject({response: {status: 403}}); });
 expect(mockCardMount).toHaveBeenCalledTimes(mounts + 1);
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

test.each(['newer 401', 'newer answer', 'context lock'])('an older answer after its 404 does not replace %s', async next => {
 await signedOutToday();
 const old = holdTodayReads();
 await nextRead(1);
 await act(async () => { old['/tasks/today'].reject({response: {status: 404}}); });
 if (next === 'context lock') {
  await act(async () => { await sealRecovery(); });
 } else {
  const newer = holdTodayReads();
  await nextRead(2);
  await act(async () => {
   if (next === 'newer 401') newer['/tasks/today'].reject({response: {status: 401}});
   else newer['/tasks/today'].resolve(answer);
   newer['/horses'].resolve({data: []});
  });
 }
 await act(async () => { old['/horses'].resolve({data: []}); });
 expect(screen.queryByTestId('today-tasks-read-refused')).toBeNull();
 expect(Boolean(screen.queryByTestId('today-tasks-read-signed-out'))).toBe(next === 'newer 401');
 expect(Boolean(screen.queryByTestId('complete-btn-gate'))).toBe(next === 'newer answer');
});

// The lead (24 Nov 2026), on CodeRabbit's note at 61caaa4c: an answer that arrives is applied unless a newer answer has
// already been applied, and a slow server never leaves the page waiting for ever. Main applies every answer.
const dayOf=(title)=>({data:{groups:{due_now:[{id:'gate',category:'custom',title,status:'due',scheduled_at:'2026-10-19T12:00:00Z'}]},counts:{},timezone:'America/Denver'}});
const synced=(count)=>Array.from({length:count},(_unused,index)=>({id:`q${index+1}`,state:'synced',task_id:`t${index+1}`,kind:'single'}));
const nextRead=async(count)=>{await act(async()=>{mockSyncListener(synced(count));});};
const shows=(title)=>screen.queryAllByText(title).length>0;

test('three overlapping reads, each landing after the next has started, are shown as they land, in order',async()=>{
 const land=[];today=()=>new Promise(resolve=>{land.push(resolve);});
 await show();                                       // read 1 is out
 await nextRead(1);                                  // read 2 starts before read 1 lands
 await act(async()=>{land[0](dayOf('First answer'));});
 expect(shows('First answer')).toBe(true);
 await nextRead(2);                                  // read 3 starts before read 2 lands
 await act(async()=>{land[1](dayOf('Second answer'));});
 expect(shows('Second answer')).toBe(true);
 await act(async()=>{land[2](dayOf('Third answer'));});
 expect(shows('Third answer')).toBe(true);
 expect(screen.queryByTestId('today-tasks-read-stale')).not.toBeInTheDocument();
});

test('an older answer that lands after a newer one is ignored',async()=>{
 const land=[];today=()=>new Promise(resolve=>{land.push(resolve);});
 await show();
 await nextRead(1);
 await act(async()=>{land[1](dayOf('Newer answer'));});
 expect(shows('Newer answer')).toBe(true);
 await act(async()=>{land[0](dayOf('Older answer'));});
 expect(shows('Newer answer')).toBe(true);
 expect(shows('Older answer')).toBe(false);
});

test('a first load under sustained slowness leaves "Composing today…" as soon as the first answer lands',async()=>{
 const land=[];today=()=>new Promise(resolve=>{land.push(resolve);});
 await show();
 await nextRead(1);await nextRead(2);                // two more polls start before any answer
 expect(screen.getByText('Composing today…')).toBeInTheDocument();
 await act(async()=>{land[0](dayOf('First answer'));});
 expect(screen.queryByText('Composing today…')).not.toBeInTheDocument();
 expect(shows('First answer')).toBe(true);
});

test('an older answer that lands after a newer read failed is shown, marked as possibly out of date',async()=>{
 let landOlder;let calls=0;
 today=()=>{calls+=1;return calls===1?new Promise(resolve=>{landOlder=resolve;}):Promise.reject({response:{status:500}});};
 await show();
 await nextRead(1);                                  // the newer read fails while the older one is still out
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 await act(async()=>{landOlder(dayOf('Older answer'));});
 expect(shows('Older answer')).toBe(true);
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();
});

test('an older answer that lands after a newer read was refused stays off the page',async()=>{
 let landOlder;let calls=0;
 today=()=>{calls+=1;return calls===1?new Promise(resolve=>{landOlder=resolve;}):Promise.reject({response:{status:403}});};
 await show();
 await nextRead(1);
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 await act(async()=>{landOlder(dayOf('Older answer'));});
 expect(shows('Older answer')).toBe(false);
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
});

test('Try again keeps waiting while the newest read is out, though an older read comes back',async()=>{
 let failOlder;let calls=0;
 today=()=>{calls+=1;return calls===1?Promise.reject({response:{status:500}})
   :calls===2?new Promise((_resolve,reject)=>{failOlder=reject;}):new Promise(()=>{});};
 await show();                                       // the first read fails
 await act(async()=>{fireEvent.click(screen.getByTestId('today-tasks-read-failed').querySelector('button'));});   // Try again
 await nextRead(1);                                  // a poll starts while that read is out
 await act(async()=>{failOlder({response:{status:500}});});   // the Try again read comes back; the poll is still out
 const button=screen.getByTestId('today-tasks-read-failed').querySelector('button');
 expect(button).toHaveTextContent('Trying again…');
 expect(button).toBeDisabled();
});

// The delta review of ae4679dc: a removal is never lost behind a newer read that merely failed.
test.each([[403,'today-tasks-read-refused'],[401,'today-tasks-read-signed-out']])(
 'an older read that answers %s after a newer read failed still removes the tasks',async(status,line)=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 let endOlder;let calls=0;
 today=()=>{calls+=1;return calls===1?new Promise((_resolve,reject)=>{endOlder=reject;}):Promise.reject({response:{status:500}});};
 await nextRead(1);                                  // the older read is out
 await nextRead(2);                                  // the newer read fails at once
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();
 await act(async()=>{endOlder({response:{status}});});
 expect(screen.getByTestId(line)).toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

// CodeRabbit (#1699, at ae4679dc): the same removal across three reads. The newest fails, the middle one finds the
// sign-in ended, and the oldest then answers: no tasks, and the sign-in line.
test('read 3 fails, read 2 answers 401, then read 1 answers: no tasks, and the sign-in line',async()=>{
 const settle=[];today=()=>new Promise((resolve,reject)=>{settle.push({resolve,reject});});
 await show();                                       // read 1 is out
 await nextRead(1);                                  // read 2 is out
 await nextRead(2);                                  // read 3 is out
 await act(async()=>{settle[2].reject({response:{status:500}});});
 expect(screen.getByTestId('today-tasks-read-failed')).toBeInTheDocument();
 await act(async()=>{settle[1].reject({response:{status:401}});});
 expect(screen.getByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 await act(async()=>{settle[0].resolve(dayOf('Oldest answer'));});
 expect(shows('Oldest answer')).toBe(false);
 expect(screen.getByTestId('today-tasks-read-signed-out')).toHaveTextContent('Sign in again to see this.');
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
});

// FF-01-R006 (R006-1c-4), C2: the plan's own smallest change, which the lead accepted with the split ("SPLIT: three PRs
// in order, 1c-3 the badge, 1c-4 Today's four, 1c-5 the trainer cards."). The lock seals the page: if the read that
// was out comes back, it is out of scope and shows nothing, so it can never end the spinner. The lock ends it, and the
// sync time goes with the tasks, as the engine pages' lock ends their loading.
test('a lock while a refresh is out leaves no spinner and no sync time, and the read that lands after it changes nothing',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 expect(screen.getByTestId('last-synced')).toHaveTextContent(/^synced$/);
 let landLate;today=()=>new Promise(resolve=>{landLate=resolve;});
 // A refresh is out.
 await nextRead(1);
 expect(screen.getByTestId('last-synced')).toHaveAttribute('data-refreshing','yes');
 // The page is locked.
 await act(async()=>{await sealRecovery();});
 expect(screen.getByTestId('last-synced')).toHaveAttribute('data-refreshing','no');
 expect(screen.getByTestId('last-synced')).toHaveTextContent('never synced');
 expect(screen.queryByText('Composing today…')).not.toBeInTheDocument();
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
 // The read that was out lands after the lock.
 await act(async()=>{landLate(answer);});
 expect(screen.queryByTestId('complete-btn-gate')).not.toBeInTheDocument();
 expect(screen.getByTestId('last-synced')).toHaveAttribute('data-refreshing','no');
 expect(screen.getByTestId('last-synced')).toHaveTextContent('never synced');
});

test('a lock while the first read is out leaves no "Composing today…" and no spinner',async()=>{
 today=()=>new Promise(()=>{});
 await show();
 expect(screen.getByText('Composing today…')).toBeInTheDocument();
 expect(screen.getByTestId('last-synced')).toHaveAttribute('data-refreshing','yes');
 await act(async()=>{await sealRecovery();});
 expect(screen.queryByText('Composing today…')).not.toBeInTheDocument();
 expect(screen.getByTestId('last-synced')).toHaveAttribute('data-refreshing','no');
 expect(screen.getByTestId('filter-chip-all')).toHaveTextContent('All: Unavailable');
});

// FF-01-R006 (R006-1c-4), the lead's choice B on C4 (29 Nov 2026): "A 403 shows the server accepted the session, so
// "Sign in again" beside it is false; the refusal wins in both orders, as the 24 Nov rule reads, and a lone 404 still
// says nothing about the session." After a 401, a reload whose two reads are refused, one with a 404 and the other with
// a 403, ends on the refusal with the cards back, whichever read gives which and whichever lands first. A failure is
// still said as it arrives: where the 404 lands first, the sign-in line stays until the 403 lands.
test.each([
 ['the task read 403 lands first, then the horses read 404','/tasks/today',403,'/horses',404,'today-tasks-read-refused'],
 ['the horses read 404 lands first, then the task read 403','/horses',404,'/tasks/today',403,'today-tasks-read-signed-out'],
 ['the task read 404 lands first, then the horses read 403','/tasks/today',404,'/horses',403,'today-tasks-read-signed-out'],
 ['the horses read 403 lands first, then the task read 404','/horses',403,'/tasks/today',404,'today-tasks-read-refused'],
])('after a 401, a 404 and a 403 from the same reload are a refusal, whichever lands first: %s',async(_order,firstPath,firstStatus,laterPath,laterStatus,between)=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await nextRead(1);
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 const refuse={};
 api.get.mockImplementation(path=>(path==='/tasks/today'||path==='/horses')?new Promise((_resolve,reject)=>{refuse[path]=reject;})
   :Promise.reject({response:{status:404}}));
 // The reload: both reads are out.
 await nextRead(2);
 await act(async()=>{refuse[firstPath]({response:{status:firstStatus}});});
 // Said as it arrives.
 expect(screen.getByTestId(between)).toBeInTheDocument();
 await act(async()=>{refuse[laterPath]({response:{status:laterStatus}});});
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

// The same across two reloads that overlap (the lead asked for it with choice B): each reload's task read is refused
// with a 403 and its horses read with a 404, and the four land interleaved. An older reload's late 403 is not shown
// over a newer reload's word on the tasks; the newer reload's 403 is, so the refusal is what ends on the page.
test.each([
 ['first task read 403, second task read 403, first horses read 404, second horses read 404',
  [['/tasks/today',0,403],['/tasks/today',1,403],['/horses',0,404],['/horses',1,404]]],
 ['first horses read 404, second horses read 404, first task read 403, second task read 403',
  [['/horses',0,404],['/horses',1,404],['/tasks/today',0,403],['/tasks/today',1,403]]],
])('after a 401, two overlapping reloads of a 403 and a 404 end on the refusal: %s',async(_order,landings)=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await nextRead(1);
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 // Every read of each path stays out until the test refuses it, in the order it was asked.
 const out={'/tasks/today':[],'/horses':[]};
 api.get.mockImplementation(path=>out[path]?new Promise((_resolve,reject)=>{out[path].push(reject);})
   :Promise.reject({response:{status:404}}));
 await nextRead(2);   // the first reload
 await nextRead(3);   // the second, while the first is still out
 for (const [path,index,status] of landings) {
  await act(async()=>{out[path][index]({response:{status}});});
 }
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

// The independent review of 1c-4: a lock between the two reads' answers seals the page, and the read that lands after
// it says nothing there, whichever it is.
test.each([
 ['the task read 404 lands, then the lock, then the horses read 403','/tasks/today',404,'/horses',403],
 ['the task read 403 lands, then the lock, then the horses read 404','/tasks/today',403,'/horses',404],
])('after a 401, a lock between a reload\'s 404 and 403 leaves nothing the later read says: %s',async(_order,firstPath,firstStatus,laterPath,laterStatus)=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await nextRead(1);
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 const refuse={};
 api.get.mockImplementation(path=>(path==='/tasks/today'||path==='/horses')?new Promise((_resolve,reject)=>{refuse[path]=reject;})
   :Promise.reject({response:{status:404}}));
 await nextRead(2);
 await act(async()=>{refuse[firstPath]({response:{status:firstStatus}});});
 await act(async()=>{await sealRecovery();});
 await act(async()=>{refuse[laterPath]({response:{status:laterStatus}});});
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
});

// The delta review of 1c-4: the lock resets the failure shown, so the tests above cannot tell whether a read that lands
// on a sealed page is kept out by the page's scope check. Here the read that was out when the lock came fails on its
// own, in each of the three ways a read can fail, and the sealed page says none of them.
test.each([[403],[401],[500]])('a lock while a refresh is out, then that read fails (%s): the sealed page says nothing',async(status)=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 let failLate;today=()=>new Promise((_resolve,reject)=>{failLate=reject;});
 await nextRead(1);
 await act(async()=>{await sealRecovery();});
 await act(async()=>{failLate({response:{status}});});
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-failed')).not.toBeInTheDocument();
});

// A 403 with a failed other read is a refusal in either order too, as on main.
test.each([
 ['the task read 403 lands first, then the horses read 500','/tasks/today',403,'/horses',500],
 ['the horses read 500 lands first, then the task read 403','/horses',500,'/tasks/today',403],
])('after a 401, a 403 with a failed other read is a refusal: %s',async(_order,firstPath,firstStatus,laterPath,laterStatus)=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await nextRead(1);
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 const fail={};
 api.get.mockImplementation(path=>(path==='/tasks/today'||path==='/horses')?new Promise((_resolve,reject)=>{fail[path]=reject;})
   :Promise.reject({response:{status:404}}));
 await nextRead(2);
 await act(async()=>{fail[firstPath]({response:{status:firstStatus}});});
 await act(async()=>{fail[laterPath]({response:{status:laterStatus}});});
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

test('a 404 that lands after a newer read answered leaves the answer, never the sign-in line',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await nextRead(1);
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 const refuse={};
 api.get.mockImplementation(path=>(path==='/tasks/today'||path==='/horses')?new Promise((_resolve,reject)=>{refuse[path]=reject;})
   :Promise.reject({response:{status:404}}));
 await nextRead(2);
 await act(async()=>{refuse['/tasks/today']({response:{status:403}});});
 expect(screen.getByTestId('today-tasks-read-refused')).toBeInTheDocument();
 // A newer read answers before the older read's 404 lands.
 api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve(answer):path==='/horses'?Promise.resolve({data:[]})
   :Promise.reject({response:{status:404}}));
 await nextRead(3);
 expect(await screen.findByTestId('complete-btn-gate')).toBeInTheDocument();
 await act(async()=>{refuse['/horses']({response:{status:404}});});
 expect(screen.getByTestId('complete-btn-gate')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-refused')).not.toBeInTheDocument();
 expect(screen.getByTestId('card-zone')).toBeInTheDocument();
});

test('after a 401 and then an answer, a 404 is said as a refusal again, never as the sign-in line',async()=>{
 await show();
 await screen.findByTestId('complete-btn-gate');
 today=()=>Promise.reject({response:{status:401}});
 await nextRead(1);
 expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
 today=()=>Promise.resolve(answer);
 await nextRead(2);
 expect(await screen.findByTestId('complete-btn-gate')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:404}});
 await nextRead(3);
 expect(screen.getByTestId('today-tasks-read-refused')).toHaveTextContent("Today's tasks aren't available to you.");
 expect(screen.queryByTestId('today-tasks-read-signed-out')).not.toBeInTheDocument();
});
