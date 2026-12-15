// FF-21-R003 follow-up: the move also names the staff role the task had when the form opened (expected_assignee_role),
// beside the person. A task held by a role has no person, so the role is what lets the server's stale check
// (core/care_task_reassignment.py) see that another lead moved it. A board read while the form is open never changes
// what the move expects; after the server's 409, only "Try again" takes the task as the board now shows it.
import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()}}));
import {api} from '../../lib/api';
import ReassignTask,{useReassignForms} from './ReassignTask';

const byRole={id:'hay',title:'Morning hay',status:'due',assignee_user_id:null,assignee_role:'groom'};
const config={_expectedUser:'lead',_expectedBarn:'barn'};
let forms;
function Harness({shown,onChanged}){
  forms=useReassignForms({capture:()=>()=>true,requestConfig:config,locked:false,onChanged});
  return <ReassignTask task={shown} reassign={forms}/>;
}
beforeEach(()=>{jest.clearAllMocks();api.get.mockResolvedValue({data:{items:[]}});});
// The board's row for the task, and a way to show the row a later board read brought.
const mount=(shown=byRole)=>{
  const onChanged=jest.fn();
  const view=render(<Harness shown={shown} onChanged={onChanged}/>);
  return {onChanged,boardNowShows:(row)=>view.rerender(<Harness shown={row} onChanged={onChanged}/>)};
};
const openForm=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});};
const fill=(target,reason)=>{
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:target}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:reason}});
};
const send=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});};
const keep=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-keep'));});};
const bodies=()=>api.post.mock.calls.map(call=>call[1]);
const landed=()=>Promise.resolve({data:{task:{},reassignment:{id:'trs_1'},replayed:false}});
const refuse=(status,detail)=>Promise.reject({response:{status,data:{detail}}});
// core/care_task_reassignment.py: the stale check's 409, with the assignment the server read.
const STALE={code:'care_reassign_stale',message:'This task was moved since you opened it; reload it.',
  current:{assignee_user_id:null,assignee_role:'trainer'}};
const WORDS='This task was moved since you opened it; reload it.';

test('the move names the role the task had when the form opened, whatever the board shows later',async()=>{
  api.post.mockImplementation(landed);
  const {boardNowShows}=mount();
  await openForm();
  fill('role:working_student','Students cover');
  boardNowShows({...byRole,assignee_role:'trainer'});   // another lead moved it, and the board read that
  await send();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(bodies()[0]).toEqual({assignee_user_id:null,assignee_role:'working_student',reason:'Students cover',
    client_reassign_id:expect.any(String),expected_assignee_user_id:null,expected_assignee_role:'groom'});
});

test.each([
  ['no role field',{id:'hay',title:'Morning hay',status:'due',assignee_user_id:'groom-1'}],
  ['a null role',{id:'hay',title:'Morning hay',status:'due',assignee_user_id:'groom-1',assignee_role:null}],
  ['an empty role',{id:'hay',title:'Morning hay',status:'due',assignee_user_id:'groom-1',assignee_role:''}],
])('a task with %s expects no role: the field is sent as null',async(_label,row)=>{
  api.post.mockImplementation(landed);
  mount(row);
  await openForm();
  fill('role:groom','Grooms take it');
  await send();
  expect(bodies()[0]).toHaveProperty('expected_assignee_role',null);
  expect(bodies()[0].expected_assignee_user_id).toBe('groom-1');
});

test('a task with a person and a role expects both',async()=>{
  api.post.mockImplementation(landed);
  mount({...byRole,assignee_user_id:'groom-1'});
  await openForm();
  fill('role:trainer','Trainers today');
  await send();
  expect(bodies()[0].expected_assignee_user_id).toBe('groom-1');
  expect(bodies()[0].expected_assignee_role).toBe('groom');
});

test('after the stale 409 the form stays open with the server\'s words, and Try again names the role the board now shows',async()=>{
  api.post.mockImplementationOnce(()=>refuse(409,STALE)).mockImplementationOnce(landed);
  const {onChanged,boardNowShows}=mount();
  await openForm();
  fill('role:working_student','Students cover');
  await send();
  expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent(WORDS);
  expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Students cover');
  expect(screen.getByTestId('reassign-hay-send')).toHaveTextContent('Try again');
  expect(onChanged).toHaveBeenCalledTimes(1);   // the board is read again
  boardNowShows({...byRole,assignee_role:'trainer'});
  expect(api.post).toHaveBeenCalledTimes(1);   // the board's new row sends nothing by itself
  await send();
  expect(bodies().map(body=>body.expected_assignee_role)).toEqual(['groom','trainer']);
  expect(bodies().map(body=>body.expected_assignee_user_id)).toEqual([null,null]);
  expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('Moved to anyone with the working student role.');
});

test('after the 409, a row the board now shows with a person and no role field expects no role: null is sent',async()=>{
  api.post.mockImplementationOnce(()=>refuse(409,{...STALE,current:{assignee_user_id:'groom-2',assignee_role:null}}))
    .mockImplementationOnce(landed);
  const {boardNowShows}=mount();
  await openForm();
  fill('role:working_student','Students cover');
  await send();
  boardNowShows({id:'hay',title:'Morning hay',status:'due',assignee_user_id:'groom-2'});   // Today's row check allows a row with no role
  await send();
  expect(bodies()[1]).toHaveProperty('expected_assignee_role',null);
  expect(bodies()[1].expected_assignee_user_id).toBe('groom-2');
});

test('a resend after no clear answer names the same role and carries the same id, whatever the board shows by then',async()=>{
  api.post.mockImplementationOnce(()=>Promise.reject(new Error('Network Error'))).mockImplementationOnce(landed);
  const {boardNowShows}=mount();
  await openForm();
  fill('role:working_student','Students cover');
  await send();
  expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This move may not have gone through.');
  boardNowShows({...byRole,assignee_role:'working_student'});   // it may have landed: the board shows where it went
  await send();
  expect(bodies().map(body=>body.expected_assignee_role)).toEqual(['groom','groom']);
  expect(bodies()[1].client_reassign_id).toBe(bodies()[0].client_reassign_id);
});

test('a Try again that gets no clear answer is resent from the role it was sent from',async()=>{
  api.post.mockImplementationOnce(()=>refuse(409,STALE))
    .mockImplementationOnce(()=>Promise.reject(new Error('Network Error'))).mockImplementationOnce(landed);
  const {boardNowShows}=mount();
  await openForm();
  fill('role:working_student','Students cover');
  await send();
  boardNowShows({...byRole,assignee_role:'trainer'});
  await send();   // Try again, from the trainer role; no clear answer
  boardNowShows({...byRole,assignee_role:'barn_manager'});
  await send();   // the same move again
  expect(bodies().map(body=>body.expected_assignee_role)).toEqual(['groom','trainer','trainer']);
  expect(bodies()[2].client_reassign_id).toBe(bodies()[1].client_reassign_id);
  expect(bodies()[1].client_reassign_id).not.toBe(bodies()[0].client_reassign_id);
});

test('a form closed and opened again expects the role the board shows then',async()=>{
  api.post.mockImplementation(landed);
  const {boardNowShows}=mount();
  await openForm();
  await keep();
  boardNowShows({...byRole,assignee_role:'trainer'});
  await openForm();
  fill('role:working_student','Students cover');
  await send();
  expect(bodies()[0].expected_assignee_role).toBe('trainer');
});
