import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../../lib/api',()=>({...jest.requireActual('../../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../CareEditorStatus',()=>()=>null);
import {api} from '../../lib/api';
import TaskCard from './TaskCard';
const task={id:'feed-task',category:'feed',title:'Morning feed',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['horse'],payload:{grain_type:'Senior',grain_lbs:2,supplements:'Salt',instructions:'Scheduled directions'}};
test('Today shows feed instructions without dispatching care; explicit completion keeps its existing evidence handoff',async()=>{
 api.get.mockResolvedValue({data:{horse_id:'horse',meals:[]}});
 const complete=jest.fn(async()=>true),skip=jest.fn();render(<TaskCard task={task} horses={{horse:{name:'Juniper'}}} onComplete={complete} onSkip={skip} syncStateForTask={()=>null}/>);
 expect(screen.getByText('Scheduled directions')).toBeInTheDocument();expect(screen.getByText('Salt')).toBeInTheDocument();
 await screen.findByText('No current meals are recorded.');
 const detail=screen.getByTestId('feed-instructions-feed-task');
 fireEvent.touchStart(detail,{touches:[{clientX:10}]});fireEvent.touchMove(detail,{touches:[{clientX:140}]});fireEvent.touchEnd(detail);
 expect(complete).not.toHaveBeenCalled();expect(skip).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'I reviewed the current feed instructions'}));
 fireEvent.click(screen.getByRole('button',{name:'Complete task'}));
 await waitFor(()=>expect(complete).toHaveBeenCalledTimes(1));expect(complete).toHaveBeenCalledWith(task,{evidence_attachments:[]});
});

test('FF-08-R009: a task links to each named horse\'s current care plan',()=>{
  api.get.mockResolvedValue({data:{horse_id:'horse',meals:[]}});
  render(<TaskCard task={task} horses={{horse:{name:'Juniper'}}} onComplete={jest.fn()} onSkip={jest.fn()} syncStateForTask={()=>null}/>);
  expect(screen.getByTestId('task-instructions-link-horse')).toHaveAttribute('href','/horses/horse?tab=care#care-plan');
  expect(screen.getByTestId('task-instructions-link-horse')).toHaveTextContent('View current instructions');
});

test('FF-08-R005: a horse with changed instructions is flagged on its task; an urgent change says to review before done',()=>{
  api.get.mockResolvedValue({data:{horse_id:'horse',meals:[]}});
  const custom={...task,id:'muck',category:'custom',title:'Muck out'};
  const {rerender}=render(<TaskCard task={custom} horses={{horse:{name:'Juniper'}}} onComplete={jest.fn()} onSkip={jest.fn()} syncStateForTask={()=>null}
    instructionReviews={{horse:{version:3,urgent:false,horseName:'Juniper'}}}/>);
  expect(screen.getByTestId('task-instruction-review-horse')).toHaveTextContent('Instructions changed. Review version 3');
  expect(screen.getByTestId('task-instruction-review-horse')).toHaveAttribute('href','/care/instruction-reviews');
  rerender(<TaskCard task={custom} horses={{horse:{name:'Juniper'}}} onComplete={jest.fn()} onSkip={jest.fn()} syncStateForTask={()=>null}
    instructionReviews={{horse:{version:3,urgent:true,horseName:'Juniper'}}}/>);
  expect(screen.getByTestId('task-instruction-review-horse')).toHaveTextContent('Urgent: instructions changed. Review before marking done');
  rerender(<TaskCard task={custom} horses={{horse:{name:'Juniper'}}} onComplete={jest.fn()} onSkip={jest.fn()} syncStateForTask={()=>null}/>);
  expect(screen.queryByTestId('task-instruction-review-horse')).not.toBeInTheDocument();
});
