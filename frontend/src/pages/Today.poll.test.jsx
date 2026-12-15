// FF-01-R006 (R006-1c-4): Today's 60-second poll. The lead's R006-1c rulings (28 Nov 2026): "C1: the 60-second poll
// skips while a read is out, Today only. No shared request timeout in this work: that reaches every screen and is its
// own decision."
// The poll is the timer alone: a read the user or a synced write starts still starts as it did. The real badge; jest's
// modern fake timers drive the poll, and no clock is pinned.
import React from 'react';
import {act,render,screen} from '@testing-library/react';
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
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import Today from './Today';

const dayOf=(title)=>({data:{groups:{due_now:[{id:'gate',category:'custom',title,status:'due',scheduled_at:'2026-10-19T12:00:00Z'}]},counts:{},timezone:'America/Denver'}});
const shows=(title)=>screen.queryAllByText(title).length>0;
// Every read of the day the page starts, counted as it is asked.
const taskReads=()=>api.get.mock.calls.filter(([path])=>path==='/tasks/today').length;
const synced=(count)=>Array.from({length:count},(_unused,index)=>({id:`q${index+1}`,state:'synced',task_id:`t${index+1}`,kind:'single'}));
let land;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();jest.useFakeTimers();
  // Each read of the day stays out until the test answers it by hand.
  land=[];
  api.get.mockImplementation(path=>path==='/tasks/today'?new Promise(resolve=>{land.push(resolve);})
    :path==='/horses'?Promise.resolve({data:[]}):Promise.reject({response:{status:404}}));});
afterEach(()=>{jest.useRealTimers();});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});};
const wait=async(ms)=>{await act(async()=>{jest.advanceTimersByTime(ms);});};

test('the 60-second poll skips while a read is out, and the next tick after it is back starts one',async()=>{
 await show();
 // The first read is out.
 expect(taskReads()).toBe(1);
 await wait(60_000);
 expect(taskReads()).toBe(1);
 // 120 seconds.
 await wait(60_000);
 expect(taskReads()).toBe(1);
 await act(async()=>{land[0](dayOf('First answer'));});
 expect(shows('First answer')).toBe(true);
 // The next tick.
 await wait(60_000);
 expect(taskReads()).toBe(2);
});

// The lead's choice A on C1 (29 Nov 2026): "The skip exists to stop overlapping reads, not to stop refresh, so a hung
// read must not freeze Today: skip at most two ticks while the newest read is out, read again on the third, and test
// the hung-socket case (no answer ever) recovering within three ticks."
test('a read that never answers holds the poll for two ticks only: the third tick reads again, and its answer ends the spinner',async()=>{
 await show();
 // The first read never answers.
 await wait(60_000);
 expect(taskReads()).toBe(1);
 await wait(60_000);
 expect(taskReads()).toBe(1);
 await wait(60_000);
 expect(taskReads()).toBe(2);
 await act(async()=>{land[1](dayOf('Second answer'));});
 expect(shows('Second answer')).toBe(true);
 expect(screen.getByTestId('today-last-synced')).toBeEnabled();
 expect(screen.getByTestId('today-last-synced').querySelector('svg')).not.toHaveClass('animate-spin');
});

test('the read the third tick starts gets two skips of its own',async()=>{
 await show();
 // Neither read ever answers.
 await wait(180_000);
 expect(taskReads()).toBe(2);
 await wait(60_000);
 expect(taskReads()).toBe(2);
 await wait(60_000);
 expect(taskReads()).toBe(2);
 await wait(60_000);
 expect(taskReads()).toBe(3);
});

test('an answer to a read that outlasted the poll ends the spinner',async()=>{
 await show();
 // Two ticks while the first read is out.
 await wait(120_000);
 await act(async()=>{land[0](dayOf('First answer'));});
 expect(shows('First answer')).toBe(true);
 expect(screen.getByTestId('today-last-synced')).toBeEnabled();
 expect(screen.getByTestId('today-last-synced').querySelector('svg')).not.toHaveClass('animate-spin');
});

test('a synced write while a read is out still starts a read',async()=>{
 await show();
 expect(taskReads()).toBe(1);
 // A write synced: Today reads again.
 await act(async()=>{mockSyncListener(synced(1));});
 expect(taskReads()).toBe(2);
});

test('an older read that comes back while the newest is out does not let the poll read',async()=>{
 // Read 1 is out, then a synced write starts read 2.
 await show();
 await act(async()=>{mockSyncListener(synced(1));});
 // The older read is back; the newest is still out.
 await act(async()=>{land[0](dayOf('First answer'));});
 expect(shows('First answer')).toBe(true);
 await wait(60_000);
 expect(taskReads()).toBe(2);
});

test('the poll waits on the newest read: once it is back, the next tick reads, though an older read is still out',async()=>{
 // Read 1 is out, then a synced write starts read 2.
 await show();
 await act(async()=>{mockSyncListener(synced(1));});
 await wait(60_000);
 expect(taskReads()).toBe(2);
 // The newest read is back; read 1 is still out.
 await act(async()=>{land[1](dayOf('Second answer'));});
 expect(shows('Second answer')).toBe(true);
 await wait(60_000);
 expect(taskReads()).toBe(3);
});
