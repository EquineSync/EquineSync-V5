import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor,mockTask,mockAvailable;
const mockComplete=jest.fn(async()=>true),mockSkip=jest.fn(),mockReference=jest.fn(),mockCleanup=jest.fn();
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(async()=>true),complete:mockCleanup}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:mockAvailable,reference:mockReference}));
jest.mock('./CareEditorStatus',()=>()=>null);
jest.mock('../lib/engineTasks',()=>({...jest.requireActual('../lib/engineTasks'),useEngineTasksToday:()=>({tasks:[mockTask],horses:{horse:{name:'Juniper'}},loading:false,complete:mockComplete,skip:mockSkip,syncStateForTask:()=>null})}));
import {api} from '../lib/api';
import TaskCard from './today/TaskCard';
import Feed from '../pages/Feed';
const valid=(horse='horse')=>({data:{horse_id:horse,meals:[{feed_template_id:'meal-'+horse,task_template_id:'template',meal:'morning',time:'07:00',ration:'Recorded ration',instructions:'Current instruction '+horse,on_schedule:true}]}});
const card=()=> <TaskCard task={mockTask} horses={{horse:{name:'Juniper'}}} onComplete={mockComplete} onSkip={mockSkip} syncStateForTask={()=>null}/>;
const review=()=>fireEvent.click(screen.getByRole('button',{name:'I reviewed the current feed instructions'}));
beforeEach(()=>{jest.clearAllMocks();mockActor={id:'worker',role:'groom',barn_id:'barn'};mockAvailable=[];mockTask={id:'task',template_id:'template',category:'feed',title:'Morning feed',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['horse'],payload:{grain_lbs:1,instructions:'Scheduled snapshot'}};api.get.mockResolvedValue(valid());mockReference.mockResolvedValue({attachment_id:'file'});});
test('current success requires explicit review; refresh withdraws admission synchronously and successful refresh requires fresh review',async()=>{
 render(card());await screen.findByText('Current instruction horse');const complete=screen.getByRole('button',{name:'Complete task'});
 expect(complete).toBeDisabled();review();expect(complete).toBeEnabled();
 let finish;api.get.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 expect(complete).toBeDisabled();fireEvent.click(complete);expect(mockComplete).not.toHaveBeenCalled();
 await act(async()=>finish(valid()));expect(complete).toBeDisabled();review();expect(complete).toBeEnabled();
 fireEvent.click(complete);await waitFor(()=>expect(mockComplete).toHaveBeenCalledTimes(1));
});
test('Feed Mark is disabled after a denied refresh and reenables only after current successful read and deliberate review',async()=>{
 render(<Feed/>);await screen.findByText('Current instruction horse');expect(screen.getByRole('button',{name:'Mark'})).toBeDisabled();review();
 api.get.mockRejectedValueOnce({response:{status:404}});fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 expect(screen.getByRole('button',{name:'Mark'})).toBeDisabled();await screen.findByRole('alert');fireEvent.click(screen.getByRole('button',{name:'Mark'}));expect(mockComplete).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));await screen.findByText('Current instruction horse');expect(screen.getByRole('button',{name:'Mark'})).toBeDisabled();
 review();fireEvent.click(screen.getByRole('button',{name:'Mark'}));expect(mockComplete).toHaveBeenCalledTimes(1);expect(mockComplete).toHaveBeenCalledWith(mockTask);
});
test.each(['actor','facility','horse','task-source'])('a %s change withdraws review before a late current read may return',async kind=>{
 const view=render(card());await screen.findByText('Current instruction horse');review();
 let old;api.get.mockImplementationOnce(()=>new Promise(resolve=>{old=resolve;}));fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 api.get.mockImplementation(()=>new Promise(()=>{}));
 if(kind==='actor')mockActor={...mockActor,id:'replacement'};
 if(kind==='facility')mockActor={...mockActor,barn_id:'replacement-barn'};
 if(kind==='horse')mockTask={...mockTask,linked_horse_ids:['other']};
 if(kind==='task-source')mockTask={...mockTask,updated_at:'new-source'};
 view.rerender(card());expect(screen.getByRole('button',{name:'Complete task'})).toBeDisabled();
 await act(async()=>old(valid()));fireEvent.click(screen.getByRole('button',{name:'Complete task'}));
 expect(mockComplete).not.toHaveBeenCalled();expect(screen.getByRole('button',{name:'I reviewed the current feed instructions'})).toBeDisabled();
});
test('all linked horses need current readable instructions before review can admit completion',async()=>{
 mockTask={...mockTask,linked_horse_ids:['horse','other']};let other;
 api.get.mockImplementation(path=>path.includes('/other/')?new Promise(resolve=>{other=resolve;}):Promise.resolve(valid()));
 render(card());await screen.findByText('Current instruction horse');expect(screen.getByRole('button',{name:'I reviewed the current feed instructions'})).toBeDisabled();
 expect(screen.getByRole('button',{name:'Complete task'})).toBeDisabled();await act(async()=>other(valid('other')));review();expect(screen.getByRole('button',{name:'Complete task'})).toBeEnabled();
});
test.each(['refresh','actor'])('current %s invalidation during evidence preparation prevents dispatch and retains evidence',async kind=>{
 mockAvailable=[{attachment_id:'file',name:'evidence.jpg'}];let reference;mockReference.mockImplementationOnce(()=>new Promise(resolve=>{reference=resolve;}));
 const view=render(card());await screen.findByText('Current instruction horse');review();fireEvent.click(screen.getByRole('button',{name:'Use retained file: evidence.jpg'}));
 fireEvent.click(screen.getByRole('button',{name:'Complete task'}));await waitFor(()=>expect(mockReference).toHaveBeenCalledTimes(1));
 api.get.mockImplementation(()=>new Promise(()=>{}));
 if(kind==='refresh')fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));else{mockActor={...mockActor,id:'replacement'};view.rerender(card());}
 await act(async()=>reference({attachment_id:'file'}));expect(mockComplete).not.toHaveBeenCalled();expect(mockCleanup).not.toHaveBeenCalled();
 expect(screen.getByTestId('task-evidence-summary-task')).toHaveTextContent('1 evidence file');
});
test('denied feed instructions block right completion swipe while preserving left skip semantics',async()=>{
 api.get.mockRejectedValue({response:{status:404}});render(card());await screen.findByRole('alert');const surface=screen.getByTestId('task-row-task').firstChild;
 fireEvent.touchStart(surface,{touches:[{clientX:10}]});fireEvent.touchMove(surface,{touches:[{clientX:150}]});fireEvent.touchEnd(surface);
 await act(async()=>new Promise(resolve=>setTimeout(resolve,220)));expect(mockComplete).not.toHaveBeenCalled();
 fireEvent.touchStart(surface,{touches:[{clientX:150}]});fireEvent.touchMove(surface,{touches:[{clientX:10}]});fireEvent.touchEnd(surface);
 await waitFor(()=>expect(mockSkip).toHaveBeenCalledTimes(1));expect(mockComplete).not.toHaveBeenCalled();
});
test('a reviewed current feed task retains deliberate right-swipe completion',async()=>{
 render(card());await screen.findByText('Current instruction horse');review();const surface=screen.getByTestId('task-row-task').firstChild;
 fireEvent.touchStart(surface,{touches:[{clientX:10}]});fireEvent.touchMove(surface,{touches:[{clientX:150}]});fireEvent.touchEnd(surface);
 await waitFor(()=>expect(mockComplete).toHaveBeenCalledTimes(1));expect(mockComplete).toHaveBeenCalledWith(mockTask,{evidence_attachments:[]});
});
test('refresh during the right-swipe delay withdraws the previously prepared completion',async()=>{
 render(card());await screen.findByText('Current instruction horse');review();const surface=screen.getByTestId('task-row-task').firstChild;
 fireEvent.touchStart(surface,{touches:[{clientX:10}]});fireEvent.touchMove(surface,{touches:[{clientX:150}]});fireEvent.touchEnd(surface);
 api.get.mockImplementation(()=>new Promise(()=>{}));fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 await act(async()=>new Promise(resolve=>setTimeout(resolve,220)));expect(mockComplete).not.toHaveBeenCalled();
 expect(screen.getByRole('button',{name:'Complete task'})).toBeDisabled();
});
