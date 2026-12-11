// FF-21-R003 follow-up, on the board itself: a task held by a staff role (no person) that another lead moves to
// another role while this lead's form is open. The move carries the role the board showed when the form opened
// (expected_assignee_role), so the server's stale check refuses it (core/care_task_reassignment.py); the board is read
// again and shows the role the task has now, and only "Try again" sends the move from there.
import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'lead',role:'barn_manager',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>()=>null);jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);
jest.mock('../components/RehabReviewItems',()=>()=>null);jest.mock('../components/DocumentReviewQueue',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import Today from './Today';

// The board: one open task held by a staff role, with no person.
const hay={id:'hay',category:'feed',title:'Morning hay',status:'due',scheduled_at:'2026-12-09T12:00:00Z',assignee_user_id:null};
const STAFF={items:[{id:'groom-1',full_name:'Gale Groom',role:'groom'}]};
let hayRole; let todayReads;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();hayRole='groom';todayReads=0;
  api.get.mockImplementation(path=>{
    if(path==='/tasks/today'){todayReads+=1;
      return Promise.resolve({data:{groups:{due_now:[{...hay,assignee_role:hayRole}]},counts:{},timezone:'America/New_York',care_reassignment_enabled:true}});}
    if(path==='/horses')return Promise.resolve({data:[]});
    if(path==='/staff-portal/staff-directory')return Promise.resolve({data:STAFF});
    return Promise.reject({response:{status:404}});
  });
});
afterEach(()=>{jest.useRealTimers();});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});await screen.findByTestId('complete-btn-hay');};
const openForm=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});};
const fill=(target,reason)=>{
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:target}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:reason}});
};
const send=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});};
const poll=async()=>{await act(async()=>{jest.advanceTimersByTime(60_000);});};   // Today's 60-second poll
const row=()=>within(screen.getByTestId('task-row-hay'));
// core/care_task_reassignment.py: the stale check's 409, with the assignment the server read.
const STALE={code:'care_reassign_stale',message:'This task was moved since you opened it; reload it.',
  current:{assignee_user_id:null,assignee_role:'trainer'}};

test('to a person from a role-held task: the body names no expected person and the role the board showed',async()=>{
  api.post.mockResolvedValue({data:{task:{},reassignment:{id:'trs_1'},replayed:false}});
  await show();await openForm();
  expect(screen.queryByTestId('reassign-hay-holder')).not.toBeInTheDocument();   // no person has it, so nobody is named
  fill('person:groom-1','Gale has the feed today');
  await send();
  expect(api.post).toHaveBeenCalledTimes(1);
  const [path,body,config]=api.post.mock.calls[0];
  expect(path).toBe('/tasks/hay/reassign');
  expect(body).toEqual({assignee_user_id:'groom-1',assignee_role:null,reason:'Gale has the feed today',
    client_reassign_id:expect.any(String),expected_assignee_user_id:null,expected_assignee_role:'groom'});
  expect(config).toEqual({_expectedUser:'lead',_expectedBarn:'barn'});
});

test('a poll that shows another lead changed the role does not change what the move expects; the server refuses it',async()=>{
  jest.useFakeTimers();
  api.post.mockImplementation(()=>Promise.reject({response:{status:409,data:{detail:STALE}}}));
  await show();await openForm();
  fill('role:working_student','Students cover');
  hayRole='trainer';   // another lead moved it to the trainers
  const reads=todayReads;
  await poll();
  expect(todayReads).toBe(reads+1);
  expect(row().getByText('trainer')).toBeInTheDocument();   // the card shows the role the task has now
  await send();
  expect(api.post.mock.calls[0][1].expected_assignee_role).toBe('groom');
  expect(api.post.mock.calls[0][1].expected_assignee_user_id).toBeNull();
  expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This task was moved since you opened it; reload it.');
  expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Students cover');   // the form stays open
  expect(screen.getByTestId('reassign-hay-send')).toHaveTextContent('Try again');
});

test('after the 409 the board is read again and shows the new role, and only Try again sends the move from it',async()=>{
  api.post.mockImplementationOnce(()=>Promise.reject({response:{status:409,data:{detail:STALE}}}))
    .mockImplementationOnce(()=>Promise.resolve({data:{task:{},reassignment:{id:'trs_2'},replayed:false}}));
  await show();await openForm();
  expect(row().getByText('groom')).toBeInTheDocument();
  fill('role:working_student','Students cover');
  hayRole='trainer';
  const reads=todayReads;
  await send();
  await waitFor(()=>expect(todayReads).toBe(reads+1));
  await waitFor(()=>expect(row().getByText('trainer')).toBeInTheDocument());
  expect(row().queryByText('groom')).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);   // the reload sends nothing
  await send();
  expect(api.post.mock.calls.map(call=>call[1].expected_assignee_role)).toEqual(['groom','trainer']);
  expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('Moved to anyone with the working student role.');
});
