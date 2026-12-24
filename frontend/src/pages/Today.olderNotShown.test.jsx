// G-062: GET /tasks/today lists at most 500 open tasks from earlier barn days, the newest, and says how many older ones
// it left out (earlier_days_not_shown). Today says so in one line above the groups, singular for one.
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
const tasks=[{id:'old',category:'custom',title:'Check gate',status:'overdue',scheduled_at:'2026-11-07T22:00:00Z'},
  {id:'now',category:'custom',title:'Hay',status:'due',scheduled_at:'2026-11-09T17:30:00Z'}];
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();
  jest.useFakeTimers();jest.setSystemTime(new Date(READ_AT));
  answer({});});
const answer=(extra)=>api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{},
    timezone:'America/Denver',local_date:'2026-11-09',...extra}}):path==='/horses'?Promise.resolve({data:[]})
    :Promise.reject({response:{status:404}}));
afterEach(()=>{jest.useRealTimers();});

const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});await act(async()=>{});};

test.each([
  [2,'2 older open tasks are not shown.'],
  [1,'1 older open task is not shown.'],
  [1234,'1,234 older open tasks are not shown.'],
])('a day read that left out %s older open tasks says so above the groups',async(count,words)=>{
  answer({earlier_days_not_shown:count});
  await show();
  const line=screen.getByTestId('today-older-not-shown');
  expect(line).toHaveTextContent(words);
  // Above the groups: before the first task in the page's order.
  expect(line.compareDocumentPosition(screen.getByTestId('task-row-old'))&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test.each([[0],[undefined],[null],['3'],[-1],[2.5]])('an answer of %p left out shows no line',async(count)=>{
  answer(count===undefined?{}:{earlier_days_not_shown:count});
  await show();
  expect(screen.getByTestId('task-row-old')).toBeInTheDocument();
  expect(screen.queryByTestId('today-older-not-shown')).toBeNull();
});
