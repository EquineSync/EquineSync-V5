// FF-01-R006 (R006-1c-3): Today's "Synced" badge tells its time on the barn's clock, with the zone from Today's own read.
// Lead's record (23 Nov 2026): "LastSyncedBadge barn clock goes to R006-1c."
// The lead's R006-1c rulings (28 Nov 2026): "PROVIDER: the viewer's own zone, as barnTime does, and the badge says which clock it
// is ("your time"), never a bare HH:MM that could be read as the barn's."
// GET /tasks/today always names a zone; the read with none below is the page's own fallback, never a bare HH:MM.
// The real badge; the clock is pinned (modern fake timers), and the barn zone and instant read the same on any machine.
import React from 'react';
import {act,render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>()=>null);jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import Today from './Today';

const READ_AT='2026-11-09T17:00:00.000Z';
const HOUR=3_600_000;
const tasks=[{id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-11-09T18:00:00Z'}];
const words=(text)=>text.replace(/\s+/g,' ').trim();
let answer;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();
  jest.useFakeTimers();jest.setSystemTime(new Date(READ_AT));
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve(answer):path==='/horses'?Promise.resolve({data:[]})
    :Promise.reject({response:{status:404}}));});
afterEach(()=>{jest.useRealTimers();});

// Today reads once at READ_AT; two hours later the badge's own 30-second tick shows the time of that read.
const twoHoursLater=async()=>{
  await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});
  await act(async()=>{});
  expect(words(screen.getByTestId('today-last-synced').textContent)).toBe('Synced just now');
  jest.setSystemTime(new Date(Date.parse(READ_AT)+2*HOUR));
  act(()=>{jest.advanceTimersByTime(30_000);});
  return words(screen.getByTestId('today-last-synced').textContent);
};

test("over an hour later, Today's badge tells the read's time on the barn's clock, from the zone in Today's own read",async()=>{
 answer={data:{groups:{due_now:tasks},counts:{},timezone:'America/Denver'}};
 expect(await twoHoursLater()).toBe('Synced 10:00 AM MT');
});

test("a read that names no zone leaves the badge on the viewer's clock, and it says so",async()=>{
 answer={data:{groups:{due_now:tasks},counts:{}}};
 const viewers=words(new Date(READ_AT).toLocaleString([],{hour:'numeric',minute:'2-digit'}));
 expect(await twoHoursLater()).toBe(`Synced ${viewers}, your time`);
});
