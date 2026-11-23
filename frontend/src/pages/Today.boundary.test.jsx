// FF-01-R006 (R006-1b), the lead (23 Nov 2026): Today's task list and each card sit in their own boundary. One that throws
// while rendering shows its own failed-read state with Try again; the rest of the page still renders; the error is
// reported with its name. Try again on the task list reads the day again.
import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>()=>null);jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
// Stand-ins that throw while rendering when told to: the task list's groups, and one card.
let mockGroupThrows=false;let mockCardThrows=false;
jest.mock('../components/today/TodayGroup',()=>(props)=>{
  if(mockGroupThrows)throw new Error('a task this list cannot draw');
  return require('react').createElement('div',{'data-testid':`group-${props.groupKey}`});
});
jest.mock('../components/SyncConflictsCard',()=>()=>{
  if(mockCardThrows)throw new Error('a held write this card cannot draw');
  return require('react').createElement('div',{'data-testid':'held-writes'});
});
jest.mock('../components/ScheduleConflictsCard',()=>()=>require('react').createElement('div',{'data-testid':'conflicts'}));
import {api} from '../lib/api';
import Today from './Today';

const answer={data:{groups:{due_now:[{id:'gate',category:'custom',title:'Check gate',status:'due'}]},counts:{},timezone:'America/Denver'}};
let logged;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();mockGroupThrows=false;mockCardThrows=false;
  logged=jest.spyOn(console,'error').mockImplementation(()=>{});
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve(answer):path==='/horses'?Promise.resolve({data:[]})
    :Promise.reject({response:{status:404}}));});
afterEach(()=>{logged.mockRestore();});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});};

test('a task list that throws while drawing shows its failed-read state; the cards still render; it is reported',async()=>{
 mockGroupThrows=true;
 await show();
 expect(screen.getByTestId('today-tasks-boundary-read-failed'))
   .toHaveTextContent("Today's tasks could not be loaded. Check your connection before assuming there are none.");
 expect(screen.getByTestId('held-writes')).toBeInTheDocument();
 expect(screen.getByTestId('conflicts')).toBeInTheDocument();
 expect(logged).toHaveBeenCalledWith("Today's task list could not be shown",expect.any(Error));
});

test('a card that throws while drawing shows its own failed-read state; the task list and other cards still render',async()=>{
 mockCardThrows=true;
 await show();
 expect(screen.getByTestId('sync-conflicts-boundary-read-failed')).toHaveTextContent('Held writes could not be loaded.');
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
 expect(screen.getByTestId('conflicts')).toBeInTheDocument();
 expect(logged).toHaveBeenCalledWith('SyncConflictsCard could not be shown',expect.any(Error));
});

test('Try again on the task list reads the day again, and a good answer recovers it',async()=>{
 mockGroupThrows=true;
 await show();
 const reads=api.get.mock.calls.filter(([path])=>path==='/tasks/today').length;
 mockGroupThrows=false;
 await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Try again'}));});
 expect(api.get.mock.calls.filter(([path])=>path==='/tasks/today').length).toBe(reads+1);
 expect(screen.getByTestId('group-due_now')).toBeInTheDocument();
 expect(screen.queryByTestId('today-tasks-boundary-read-failed')).not.toBeInTheDocument();
});
