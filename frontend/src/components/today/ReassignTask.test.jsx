// FF-21-R003: answers that arrive after the page's sign-in or barn changed are ignored (useOperationalContext's
// capture()), for the staff read and for the move itself.
import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()}}));
import {api} from '../../lib/api';
import ReassignTask from './ReassignTask';

const task={id:'hay',title:'Morning hay',status:'due',assignee_user_id:null};
let live;
const capture=()=>()=>live;
beforeEach(()=>{jest.clearAllMocks();live=true;});
const mount=(onChanged=jest.fn())=>{
  render(<ReassignTask task={task} capture={capture} requestConfig={{_expectedUser:'lead',_expectedBarn:'barn'}} locked={false} onChanged={onChanged}/>);
  return onChanged;
};

test('a move answered after the context changed shows nothing and reads nothing again',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  let answer;
  api.post.mockImplementation(()=>new Promise(resolve=>{answer=resolve;}));
  const onChanged=mount();
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:'role:groom'}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering'}});
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});
  live=false;
  await act(async()=>{answer({data:{task:{},reassignment:{id:'trs_1'},replayed:false}});});
  expect(screen.queryByTestId('reassign-hay-done')).not.toBeInTheDocument();
  expect(onChanged).not.toHaveBeenCalled();
});

test('a refusal answered after the context changed is not shown',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  let fail;
  api.post.mockImplementation(()=>new Promise((_resolve,reject)=>{fail=reject;}));
  const onChanged=mount();
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:'role:groom'}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering'}});
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});
  live=false;
  await act(async()=>{fail({response:{status:409,data:{detail:{code:'care_reassign_stale',message:'This task was moved since you opened it; reload it.'}}}});});
  expect(screen.queryByText('This task was moved since you opened it; reload it.')).not.toBeInTheDocument();
  expect(onChanged).not.toHaveBeenCalled();
});

test('a staff list answered after the context changed is not listed',async()=>{
  let answer;
  api.get.mockImplementation(()=>new Promise(resolve=>{answer=resolve;}));
  mount();
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});
  live=false;
  await act(async()=>{answer({data:{items:[{id:'groom-2',full_name:'Gina Groom',role:'groom'}]}});});
  expect(screen.queryByText('Gina Groom (groom)')).not.toBeInTheDocument();
});

test('closing the form after an unanswered attempt reads the board again; the next attempt is a new id',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  api.post.mockRejectedValue(new Error('Network Error'));
  const onChanged=mount();
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:'role:groom'}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering'}});
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-keep'));});
  expect(onChanged).toHaveBeenCalledTimes(1);
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:'role:groom'}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering'}});
  await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});
  const [first,second]=api.post.mock.calls.map(call=>call[1].client_reassign_id);
  expect(second).not.toBe(first);
});
