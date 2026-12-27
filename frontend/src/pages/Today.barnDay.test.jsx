// G-059 (FF-01-R003): Today passes its own read's zone and barn day to every task card, so a task carried over from an
// earlier barn day names its date, and today's tasks tell their time on the barn's clock.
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
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{},
    timezone:'America/Denver',local_date:'2026-11-09'}}):path==='/horses'?Promise.resolve({data:[]})
    :Promise.reject({response:{status:404}}));});
afterEach(()=>{jest.useRealTimers();});

test("a task carried over from an earlier barn day names its date on Today, and today's shows the barn's time alone",async()=>{
  await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});
  await act(async()=>{});
  expect(screen.getByTestId('task-row-old')).toHaveTextContent(/Nov 7/);
  expect(screen.getByTestId('task-row-old')).toHaveTextContent(/3:00\sPM/);
  expect(screen.getByTestId('task-row-now')).toHaveTextContent(/10:30\sAM/);
  expect(screen.getByTestId('task-row-now')).not.toHaveTextContent(/Nov/);
});
