// FF-01-R006 (R006-1b), the lead (23 Nov 2026): Today's task list and each card sit in their own boundary. One that throws
// while rendering says it could not be shown, with Try again; the rest of the page still renders; the error is
// reported with its name. Try again on the task list reads the day again, and the old answer is never drawn again.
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
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
// Stand-ins. The task list's groups cannot draw a task named "poison"; each card throws while rendering when told to.
jest.mock('../components/today/TodayGroup',()=>(props)=>{
  const react=require('react');
  if(props.items.some(task=>task.title==='poison'))throw new Error('a task this list cannot draw');
  return react.createElement('div',{'data-testid':`group-${props.groupKey}`},props.items.map(task=>
    react.createElement('button',{key:task.id,type:'button','data-testid':`pick-${task.id}`,onClick:()=>props.onSelectToggle(task.id)},task.title)));
});
const mockThrowing=new Set();
const mockCard=(name)=>{
  if(mockThrowing.has(name))throw new Error(`${name} cannot draw its answer`);
  return require('react').createElement('div',{'data-testid':`card-${name}`});
};
jest.mock('../components/SyncConflictsCard',()=>()=>mockCard('SyncConflictsCard'));
jest.mock('../components/ScheduleConflictsCard',()=>()=>mockCard('ScheduleConflictsCard'));
jest.mock('../components/RehabReviewItems',()=>()=>mockCard('RehabReviewItems'));
jest.mock('../components/DocumentReviewQueue',()=>()=>mockCard('DocumentReviewQueue'));
import {api} from '../lib/api';
import Today from './Today';

const CARDS=[['SyncConflictsCard','sync-conflicts-boundary','Held writes'],['ScheduleConflictsCard','schedule-conflicts-boundary','Schedule conflicts'],
  ['RehabReviewItems','rehab-review-items-boundary','Rehab sessions over their limits'],['DocumentReviewQueue','document-review-queue-boundary','Documents to review']];
const LIST="Today's task list";
const day=(title)=>({data:{groups:{due_now:[{id:'gate',category:'custom',title,status:'due'}]},counts:{},timezone:'America/Denver'}});
let today;
let logged;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();mockThrowing.clear();
  logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  today=()=>Promise.resolve(day('Check gate'));
  api.get.mockImplementation(path=>path==='/tasks/today'?today():path==='/horses'?Promise.resolve({data:[]})
    :Promise.reject({response:{status:404}}));});
afterEach(()=>{logged.mockRestore();});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});};
const refresh=async()=>{await act(async()=>{mockSyncListener([{id:'q1',state:'synced',task_id:'x',kind:'single'}]);});};
const reports=(name)=>logged.mock.calls.filter(([first])=>first===`${name} could not be shown`).length;
const dayReads=()=>api.get.mock.calls.filter(([path])=>path==='/tasks/today').length;

test('a task list that throws while drawing says so; the cards still render; it is reported',async()=>{
 today=()=>Promise.resolve(day('poison'));
 await show();
 const failed=screen.getByTestId('today-tasks-boundary-read-failed');
 expect(failed).toHaveTextContent("Today's tasks could not be shown. Try again.");
 expect(failed).not.toHaveTextContent('Check your connection');
 CARDS.forEach(([name])=>expect(screen.getByTestId(`card-${name}`)).toBeInTheDocument());
 expect(reports(LIST)).toBe(1);
});

test.each(CARDS)('a card that throws while drawing, %s, says so; the task list and the other cards still render',
  async(name,testid,what)=>{
 mockThrowing.add(name);
 await show();
 expect(screen.getByTestId(`${testid}-read-failed`)).toHaveTextContent(`${what} could not be shown. Try again.`);
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
 CARDS.filter(([other])=>other!==name).forEach(([other])=>expect(screen.getByTestId(`card-${other}`)).toBeInTheDocument());
 expect(reports(name)).toBe(1);
});

test('Try again on the task list reads the day again; the old answer is never drawn again; a good answer recovers it',async()=>{
 today=()=>Promise.resolve(day('poison'));
 await show();
 expect(reports(LIST)).toBe(1);
 const before=dayReads();
 let answerWith;today=()=>new Promise(resolve=>{answerWith=resolve;});
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(dayReads()).toBe(before+1);
 // While the read is on its way, the old answer is not drawn into the same throw again.
 expect(screen.getByTestId('today-tasks-boundary-read-failed')).toBeInTheDocument();
 expect(screen.getByRole('button',{name:'Trying again…'})).toBeDisabled();
 expect(reports(LIST)).toBe(1);
 await act(async()=>{answerWith(day('Check gate'));});
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-boundary-read-failed')).not.toBeInTheDocument();
 expect(reports(LIST)).toBe(1);
});

test('a retry that answers the same bad day stays failed, and is reported once more',async()=>{
 today=()=>Promise.resolve(day('poison'));
 await show();
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(screen.getByTestId('today-tasks-boundary-read-failed')).toBeInTheDocument();
 expect(reports(LIST)).toBe(2);
});

test('a task list that stops drawing ends bulk mode, so nothing can be sent for tasks no longer shown',async()=>{
 await show();
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('pick-gate'));
 expect(screen.getByTestId('bulk-action-bar')).toBeInTheDocument();
 expect(screen.getByTestId('bulk-mode-toggle')).toHaveTextContent(/^Exit bulk$/);
 today=()=>Promise.resolve(day('poison'));
 await refresh();
 expect(screen.getByTestId('today-tasks-boundary-read-failed')).toBeInTheDocument();
 expect(screen.queryByTestId('bulk-action-bar')).not.toBeInTheDocument();
 expect(screen.getByTestId('bulk-mode-toggle')).toHaveTextContent(/^Bulk$/);   // bulk mode itself is off
 expect(reports(LIST)).toBe(1);
});

// The second independent review (at 89fa8577).
test('a retry that fails leaves one line and one Try again: with the list out, nothing says it may be out of date',async()=>{
 today=()=>Promise.resolve(day('poison'));
 await show();
 today=()=>Promise.reject({response:{status:500}});
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(screen.getByTestId('today-tasks-boundary-read-failed')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-read-stale')).not.toBeInTheDocument();
 expect(screen.getAllByRole('button',{name:'Try again'})).toHaveLength(1);
 // The next good answer brings the list back.
 today=()=>Promise.resolve(day('Check gate'));
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-boundary-read-failed')).not.toBeInTheDocument();
});

test('a failed refresh of a list that is drawn still says it may be out of date',async()=>{
 await show();
 today=()=>Promise.reject({response:{status:500}});
 await refresh();
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
});

test.each(CARDS)('Try again on a card, %s, brings the card back once it can be drawn',async(name,testid)=>{
 mockThrowing.add(name);
 await show();
 expect(screen.getByTestId(`${testid}-read-failed`)).toBeInTheDocument();
 mockThrowing.delete(name);
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(screen.getByTestId(`card-${name}`)).toBeInTheDocument();
 expect(screen.queryByTestId(`${testid}-read-failed`)).not.toBeInTheDocument();
});

// The narrow re-check of 205476d0: the list is out only for the answer it could not draw.
test('once the list is back, a failed refresh says it may be out of date again',async()=>{
 today=()=>Promise.resolve(day('poison'));
 await show();
 today=()=>Promise.resolve(day('Check gate'));
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
 today=()=>Promise.reject({response:{status:500}});
 await refresh();
 expect(screen.getByTestId('today-tasks-read-stale')).toBeInTheDocument();
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
});
