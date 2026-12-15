// FF-29-R005 PR 1 (COMMS_FEATURES=manager_pulse): Today carries barn management's pulse, in its own boundary. Today's
// own read says whether the pulse is on (manager_pulse_enabled, the lead, #1701 comment 7667143793): switched off,
// Today never asks for it and shows no trace of it, however the pulse's own read would have ended; other roles' Today
// never asks.
import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter,Route,Routes,useNavigate} from 'react-router-dom';
let mockUser={id:'mgr',role:'barn_manager',barn_id:'barn'};
let mockSyncListener=null;
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{mockSyncListener=fn;fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
let mockCareWatch={};
// Care's list shows the miss at once, or, with mockRowLate set, only once mockShowRow() says it has loaded. With
// mockRowId set it lists that miss whatever the address asks for.
let mockRowLate=false;let mockShowRow=()=>{};let mockRowId=null;
// Each mockShowRow() draws the row afresh, as Care reading its list again would.
jest.mock('../components/CareWatch',()=>(props)=>{mockCareWatch=props;const R=require('react');const [drawn,setDrawn]=R.useState(mockRowLate?0:1);
  mockShowRow=()=>setDrawn(n=>n+1);return drawn?R.createElement('div',{key:drawn,'data-testid':`care-miss-${mockRowId||props.recoveryMissId}`}):null;});jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
jest.mock('../components/SyncConflictsCard',()=>()=>null);
jest.mock('../components/ScheduleConflictsCard',()=>()=>null);
jest.mock('../components/RehabReviewItems',()=>()=>null);
jest.mock('../components/DocumentReviewQueue',()=>()=>null);
import {api} from '../lib/api';
import Today from './Today';
// What the real route returned: backend/tests/test_ff29_r005_manager_pulse.py keeps this file true.
import served from '../components/__fixtures__/manager_pulse.json';

let pulse;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();mockUser={id:'mgr',role:'barn_manager',barn_id:'barn'};mockRowLate=false;mockRowId=null;
  pulse=()=>Promise.resolve({data:JSON.parse(JSON.stringify(served))});
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{},counts:{},timezone:'America/Denver',manager_pulse_enabled:true}})
    :path==='/horses'?Promise.resolve({data:[]}):path==='/manager-pulse'?pulse():Promise.reject({response:{status:404}}));});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});};
const asked=()=>api.get.mock.calls.filter(([path])=>path==='/manager-pulse').length;

test('a barn manager sees the pulse on Today',async()=>{
  await show();
  const card=screen.getByTestId('manager-pulse');
  expect(within(card).getByText('Manager pulse')).toBeInTheDocument();
  expect(within(card).getByText('Missed care')).toBeInTheDocument();
  expect(asked()).toBe(1);
});

test.each(['admin','barn_owner'])('so does a %s',async(role)=>{
  mockUser={id:'x',role,barn_id:'barn'};
  await show();
  expect(within(screen.getByTestId('manager-pulse')).getByText('Manager pulse')).toBeInTheDocument();
});

test('a pulse that cannot be drawn shows its own failed state, and the rest of Today still renders',async()=>{
  const logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  pulse=()=>Promise.resolve({data:{barn_id:'barn',sources:[{key:'care_alerts',label:'Care alerts',items:null}]}});
  await show();
  expect(screen.getByTestId('manager-pulse-boundary-read-failed')).toHaveTextContent('Manager pulse');
  expect(screen.getByTestId('today-page')).toBeInTheDocument();
  logged.mockRestore();
});

// Today's refreshes are driven as Today.readStates does: each sync settling reads the day again.
let synced;
beforeEach(()=>{synced=0;});
const refresh=async()=>{synced+=1;await act(async()=>{mockSyncListener(Array.from({length:synced},(_,i)=>({id:`q${i}`,state:'synced',task_id:`t${i}`,kind:'single'})));});};
const withDay=(day)=>api.get.mockImplementation(path=>path==='/tasks/today'?day()
  :path==='/horses'?Promise.resolve({data:[]}):path==='/manager-pulse'?pulse():Promise.reject({response:{status:404}}));
const answered=()=>Promise.resolve({data:{groups:{},counts:{},timezone:'America/Denver',manager_pulse_enabled:true}});

test('a 401 after the pulse has loaded removes it with the other cards that read once; an answered read brings it back',async()=>{
  await show();
  expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care');
  expect(asked()).toBe(1);
  withDay(()=>Promise.reject({response:{status:401}}));
  await refresh();
  expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  withDay(()=>Promise.reject({response:{status:500}}));
  await refresh();
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  withDay(answered);
  await refresh();
  await waitFor(()=>expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care'));
  expect(asked()).toBe(2);   // read afresh, never the rows from before the sign-in ended
});

test("acknowledging a miss in Care reads the pulse again",async()=>{
  await show();
  expect(asked()).toBe(1);
  expect(typeof mockCareWatch.onAcknowledged).toBe('function');
  await act(async()=>{mockCareWatch.onAcknowledged();});
  await waitFor(()=>expect(asked()).toBe(2));
});

test('a refused or failed refresh, with no 401, leaves the pulse up and reads nothing again',async()=>{
  await show();
  const days=()=>api.get.mock.calls.filter(([path])=>path==='/tasks/today').length;
  const before=days();
  withDay(()=>Promise.reject({response:{status:403}}));
  await refresh();
  expect(await screen.findByTestId('today-tasks-read-refused')).toBeInTheDocument();
  withDay(()=>Promise.reject({response:{status:500}}));
  await refresh();
  expect(days()).toBe(before+2);
  expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care');
  expect(asked()).toBe(1);
});

test("the pulse says when it read on the barn's clock, as the other cards do",async()=>{
  await show();
  // With its date: a card left open overnight never passes a day-old read off as minutes old.
  expect(screen.getByTestId('manager-pulse-source-missed_care')).toHaveTextContent(/As of [A-Z][a-z]{2} \d{1,2}, \d{1,2}:\d{2}\s?[AP]M MT/);
});

const off=()=>Promise.resolve({data:{groups:{},counts:{},timezone:'America/Denver',manager_pulse_enabled:false}});
const never=()=>new Promise(()=>{});
const noTrace=()=>{
  expect(asked()).toBe(0);
  expect(screen.queryByText('Manager pulse')).toBeNull();
  expect(screen.queryByText('Checking…')).toBeNull();
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  expect(screen.queryByText("The manager pulse couldn't be loaded.")).toBeNull();
};

// Each way the pulse's own read could end, were it sent: a 404 (switched off), offline, the 15 s timeout, a 5xx, a 429.
const ENDINGS=[
  ['answered 404',()=>Promise.reject({response:{status:404}})],
  ['failed offline',()=>Promise.reject(Object.assign(new Error('Network Error'),{code:'ERR_NETWORK'}))],
  ['timed out',()=>Promise.reject(Object.assign(new Error('timeout of 15000ms exceeded'),{code:'ECONNABORTED'}))],
  ['answered 503',()=>Promise.reject({response:{status:503}})],
  ['answered 429',()=>Promise.reject({response:{status:429}})],
  ['is still out',never],
];

test.each(ENDINGS)('switched off, Today shows no trace of it and never asks (a pulse read that %s)',async(_how,ending)=>{
  withDay(off);pulse=ending;
  await show();
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  noTrace();
});

test("before Today's own read answers, nothing of the pulse is drawn and no pulse read leaves",async()=>{
  withDay(never);
  await show();
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  noTrace();
});

test.each([
  ['failed offline',()=>Promise.reject(Object.assign(new Error('Network Error'),{code:'ERR_NETWORK'}))],
  ['answered 503',()=>Promise.reject({response:{status:503}})],
  ['timed out',()=>Promise.reject(Object.assign(new Error('timeout of 15000ms exceeded'),{code:'ECONNABORTED'}))],
])("a Today read that %s never mounts the pulse",async(_how,ending)=>{
  const logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  withDay(ending);
  await show();
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  noTrace();
  logged.mockRestore();
});

test("an answer from a server that doesn't say whether the pulse is on never mounts it",async()=>{
  withDay(()=>Promise.resolve({data:{groups:{},counts:{},timezone:'America/Denver'}}));
  await show();
  noTrace();
});

test.each([['answered 503',{response:{status:503}}],['failed offline',Object.assign(new Error('Network Error'),{code:'ERR_NETWORK'})],
  ['timed out',Object.assign(new Error('timeout of 15000ms exceeded'),{code:'ECONNABORTED'})],['answered 429',{response:{status:429}}]])(
  'switched on, a first pulse read that %s says so, with Retry',async(_how,failure)=>{
  pulse=()=>Promise.reject(failure);
  await show();
  const card=screen.getByTestId('manager-pulse');
  expect(within(card).getByRole('alert')).toHaveTextContent("The manager pulse couldn't be loaded.");
  pulse=()=>Promise.resolve({data:JSON.parse(JSON.stringify(served))});
  await act(async()=>{fireEvent.click(within(card).getByRole('button',{name:'Retry'}));});
  await waitFor(()=>expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care'));
  expect(asked()).toBe(2);
});

test('switched on, the card draws nothing until its first answer',async()=>{
  let answer;pulse=()=>new Promise(r=>{answer=r;});
  await show();
  expect(asked()).toBe(1);
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  expect(screen.queryByText('Checking…')).toBeNull();
  await act(async()=>{answer({data:JSON.parse(JSON.stringify(served))});});
  expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care');
});

test("switched off between Today's read and the pulse's own (a 404), Today shows no trace of it",async()=>{
  pulse=()=>Promise.reject({response:{status:404}});
  await show();
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  expect(asked()).toBe(1);
  expect(screen.queryByText('Manager pulse')).toBeNull();
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  expect(screen.queryByText("The manager pulse couldn't be loaded.")).toBeNull();
});

test("after a 401, a change of account without a reload never mounts a pulse for the new account",async()=>{
  let view;
  await act(async()=>{view=render(<MemoryRouter><Today/></MemoryRouter>);});
  expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care');
  withDay(()=>Promise.reject({response:{status:401}}));
  await refresh();
  expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
  mockUser={id:'mgr2',role:'barn_manager',barn_id:'barn'};
  await act(async()=>{view.rerender(<MemoryRouter><Today/></MemoryRouter>);});
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  expect(asked()).toBe(1);
});

test("after a 401, a refused read never brings the pulse back on the answer from before",async()=>{
  await show();
  expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care');
  withDay(()=>Promise.reject({response:{status:401}}));
  await refresh();
  expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
  pulse=()=>Promise.reject({response:{status:404}});   // switched off meanwhile; only an answered read can say so
  withDay(()=>Promise.reject({response:{status:403}}));
  await refresh();
  expect(await screen.findByTestId('today-tasks-read-refused')).toBeInTheDocument();
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  expect(asked()).toBe(1);
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
});

// Review 3: a pulse whose boundary shows its failed line is outside the card's own seal, so Today's seal must take it
// down, or its Try again would read again after the seal (for the new account, after a change of account).
const undrawable=()=>Promise.resolve({data:{barn_id:'barn',sources:[{key:'care_alerts',label:'Care alerts',items:null}]}});
test("a pulse that failed to draw is taken down at a change of account, and never read again for the new account",async()=>{
  const logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  pulse=undrawable;
  let view;
  await act(async()=>{view=render(<MemoryRouter><Today/></MemoryRouter>);});
  expect(screen.getByTestId('manager-pulse-boundary-read-failed')).toBeInTheDocument();
  pulse=()=>Promise.resolve({data:JSON.parse(JSON.stringify(served))});
  mockUser={id:'mgr2',role:'barn_manager',barn_id:'barn'};
  await act(async()=>{view.rerender(<MemoryRouter><Today/></MemoryRouter>);});
  await act(async()=>{await new Promise(r=>setTimeout(r,20));});
  expect(screen.queryByTestId('manager-pulse-boundary-read-failed')).toBeNull();
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  expect(asked()).toBe(1);
  logged.mockRestore();
});

test("a pulse that failed to draw is taken down when the sign-in ends elsewhere",async()=>{
  const logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  const {sealRecovery}=require('../lib/recoveryLifecycle');
  pulse=undrawable;
  await show();
  expect(screen.getByTestId('manager-pulse-boundary-read-failed')).toBeInTheDocument();
  pulse=()=>Promise.resolve({data:JSON.parse(JSON.stringify(served))});
  await act(async()=>{await sealRecovery();});
  expect(screen.queryByTestId('manager-pulse-boundary-read-failed')).toBeNull();
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  expect(asked()).toBe(1);
  logged.mockRestore();
});

test("after a 401, a read that lifts the sign-in line without answering never brings the pulse back",async()=>{
  const logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  await show();
  withDay(()=>Promise.reject({response:{status:401}}));
  await refresh();
  expect(await screen.findByTestId('today-tasks-read-signed-out')).toBeInTheDocument();
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.reject({response:{status:404}})
    :path==='/horses'?new Promise((_,fail)=>setTimeout(()=>fail({response:{status:403}}),5))
    :path==='/manager-pulse'?pulse():Promise.reject({response:{status:404}}));
  await refresh();
  await act(async()=>{await new Promise(r=>setTimeout(r,30));});
  expect(screen.queryByTestId('today-tasks-read-signed-out')).toBeNull();
  expect(asked()).toBe(1);
  expect(screen.queryByTestId('manager-pulse')).toBeNull();
  logged.mockRestore();
});

test("switched off between Today's reads, the card goes and nothing more is asked",async()=>{
  await show();
  expect(screen.getByTestId('manager-pulse')).toHaveTextContent('Missed care');
  withDay(off);
  await refresh();
  await waitFor(()=>expect(screen.queryByTestId('manager-pulse')).toBeNull());
  expect(asked()).toBe(1);
});

test.each(['groom','trainer'])("a %s's Today never asks for it",async(role)=>{
  mockUser={id:'x',role,barn_id:'barn'};
  await show();
  expect(asked()).toBe(0);
  expect(screen.queryByText('Manager pulse')).toBeNull();
});

test("following a missed task's link opens Care's acknowledge form at once, not on the next refresh",async()=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  await act(async()=>{render(<MemoryRouter initialEntries={['/today']}><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
  expect(mockCareWatch.recoveryMissId).toBeNull();
  const line=screen.getByTestId(`manager-pulse-item-${missed.id}`);
  const scrolled=jest.fn();
  Element.prototype.scrollIntoView=function(){scrolled(this.getAttribute('data-testid'));};
  try{
    await act(async()=>{fireEvent.click(within(line).getByRole('link'));});
    expect(mockCareWatch.recoveryMissId).toBe(missed.id);
    // On a phone the miss and its form may be below the screen, under a long pulse: Today brings it into view.
    await waitFor(()=>expect(scrolled).toHaveBeenCalledWith(`care-miss-${missed.id}`));
  }finally{delete Element.prototype.scrollIntoView;}
});

test("a miss Care lists only after the link is followed is still brought into view, once it is there",async()=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  mockRowLate=true;
  await act(async()=>{render(<MemoryRouter initialEntries={['/today']}><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
  const scrolled=jest.fn();
  Element.prototype.scrollIntoView=function(){scrolled(this.getAttribute('data-testid'));};
  try{
    await act(async()=>{fireEvent.click(within(screen.getByTestId(`manager-pulse-item-${missed.id}`)).getByRole('link'));});
    await act(async()=>{await new Promise(r=>setTimeout(r,5));});
    expect(scrolled).not.toHaveBeenCalled();
    await act(async()=>{mockShowRow();});
    await waitFor(()=>expect(scrolled).toHaveBeenCalledWith(`care-miss-${missed.id}`));
    // Brought into view once: Care drawing the list again later never pulls the page back to it.
    await act(async()=>{mockShowRow();await new Promise(r=>setTimeout(r,5));});
    expect(scrolled).toHaveBeenCalledTimes(1);
  }finally{delete Element.prototype.scrollIntoView;}
});

test("arriving at a miss's link from another page brings it into view once Care has listed it",async()=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  mockRowLate=true;
  const scrolled=jest.fn();
  Element.prototype.scrollIntoView=function(){scrolled(this.getAttribute('data-testid'));};
  try{
    await act(async()=>{render(<MemoryRouter initialEntries={[`/today?missId=${missed.id}`]}><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
    expect(scrolled).not.toHaveBeenCalled();
    await act(async()=>{mockShowRow();});
    await waitFor(()=>expect(scrolled).toHaveBeenCalledWith(`care-miss-${missed.id}`));
  }finally{delete Element.prototype.scrollIntoView;}
});

test.each([
  ['scrolls with a wheel',e=>fireEvent.wheel(e)],['touches the screen',e=>fireEvent.touchStart(e)],
  ['presses a pointer',e=>fireEvent.pointerDown(e)],['presses a key',e=>fireEvent.keyDown(e,{key:'ArrowDown'})],
])("a reader who %s before the miss is listed is never pulled back to it",async(_how,move)=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  mockRowLate=true;
  const scrolled=jest.fn();
  Element.prototype.scrollIntoView=function(){scrolled(this.getAttribute('data-testid'));};
  try{
    await act(async()=>{render(<MemoryRouter initialEntries={[`/today?missId=${missed.id}`]}><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
    await act(async()=>{move(document.body);});
    await act(async()=>{mockShowRow();await new Promise(r=>setTimeout(r,5));});
    expect(scrolled).not.toHaveBeenCalled();
  }finally{delete Element.prototype.scrollIntoView;}
});

test("leaving the miss's link before it is listed never scrolls to it later",async()=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  mockRowLate=true;mockRowId=missed.id;
  let go;const Nav=()=>{go=useNavigate();return null;};
  const scrolled=jest.fn();
  Element.prototype.scrollIntoView=function(){scrolled(this.getAttribute('data-testid'));};
  try{
    await act(async()=>{render(<MemoryRouter initialEntries={[`/today?missId=${missed.id}`]}><Nav/><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
    await act(async()=>{go('/today');});
    await act(async()=>{mockShowRow();await new Promise(r=>setTimeout(r,5));});
    expect(scrolled).not.toHaveBeenCalled();
  }finally{delete Element.prototype.scrollIntoView;}
});

// Follows the miss's link, lets `ms` pass on a fake clock, then has Care list the miss on the real one.
const listAfter=async(ms)=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  mockRowLate=true;
  const scrolled=jest.fn();
  Element.prototype.scrollIntoView=function(){scrolled(this.getAttribute('data-testid'));};
  try{
    await act(async()=>{render(<MemoryRouter initialEntries={['/today']}><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
    jest.useFakeTimers();
    try{
      await act(async()=>{fireEvent.click(within(screen.getByTestId(`manager-pulse-item-${missed.id}`)).getByRole('link'));});
      await act(async()=>{jest.advanceTimersByTime(ms);});
    }finally{jest.useRealTimers();}
    await act(async()=>{mockShowRow();await new Promise(r=>setTimeout(r,5));});
    return scrolled.mock.calls.map(([id])=>id);
  }finally{delete Element.prototype.scrollIntoView;}
};

test("Today still waits for the miss 29.5 seconds after the link was followed",async()=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  expect(await listAfter(29500)).toEqual([`care-miss-${missed.id}`]);
});

test("Today stops waiting for the miss after 30 seconds",async()=>{
  expect(await listAfter(30500)).toEqual([]);
});

test('a browser without scrollIntoView still follows the link',async()=>{
  const missed=served.sources.find(s=>s.key==='missed_care').items.find(i=>i.status==='missed');
  await act(async()=>{render(<MemoryRouter initialEntries={['/today']}><Routes><Route path="/today" element={<Today/>}/></Routes></MemoryRouter>);});
  await act(async()=>{fireEvent.click(within(screen.getByTestId(`manager-pulse-item-${missed.id}`)).getByRole('link'));});
  await act(async()=>{await new Promise(r=>setTimeout(r,5));});
  expect(mockCareWatch.recoveryMissId).toBe(missed.id);
});
