import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockTask;
const mockComplete=jest.fn(async()=>true);
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('./CareEditorStatus',()=>()=>null);
jest.mock('../lib/engineTasks',()=>({...jest.requireActual('../lib/engineTasks'),useEngineTasksToday:()=>({tasks:[mockTask],horses:{horse:{name:'Juniper'}},loading:false,complete:mockComplete,skip:jest.fn(),syncStateForTask:()=>null})}));
import {api} from '../lib/api';
import TaskCard from './today/TaskCard';
import Feed from '../pages/Feed';
const valid=()=>({data:{horse_id:'horse',feed_plan:'Current plan',meals:[{feed_template_id:'meal',task_template_id:'template',meal:'morning',time:'07:00',ration:'1 lb',instructions:'Current verified instruction',on_schedule:true}]}});
const card=()=> <TaskCard task={mockTask} horses={{horse:{name:'Juniper'}}} onComplete={mockComplete} onSkip={jest.fn()} syncStateForTask={()=>null}/>;
beforeEach(()=>{jest.clearAllMocks();mockTask={id:'task',template_id:'template',category:'feed',title:'Morning feed',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['horse'],payload:{grain_lbs:1,instructions:'Scheduled snapshot'}};});
test('Today new Complete stays held after current instructions GET is denied',async()=>{
 api.get.mockRejectedValue({response:{status:404}});render(card());await screen.findByRole('alert');
 expect(screen.getByRole('alert')).toHaveTextContent('Refresh before recording care');
 fireEvent.click(screen.getByRole('button',{name:'Complete task'}));await act(async()=>{});
 expect(mockComplete).not.toHaveBeenCalled();
});
test('Feed new Mark stays held while first current feed GET is pending',async()=>{
 api.get.mockImplementation(()=>new Promise(()=>{}));render(<Feed/>);await screen.findByText('Loading current feed instructions…');
 fireEvent.click(screen.getByRole('button',{name:'Mark'}));await act(async()=>{});
 expect(mockComplete).not.toHaveBeenCalled();
});
test('Today new Complete stays held while explicit refresh has removed the formerly verified plan',async()=>{
 api.get.mockResolvedValueOnce(valid());render(card());await screen.findByText('Current verified instruction');
 api.get.mockImplementation(()=>new Promise(()=>{}));fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 expect(screen.queryByText('Current verified instruction')).not.toBeInTheDocument();
 fireEvent.click(screen.getByRole('button',{name:'Complete task'}));await act(async()=>{});
 expect(mockComplete).not.toHaveBeenCalled();
});
test('positive control current readable plan preserves explicit evidence handoff',async()=>{
 api.get.mockResolvedValue(valid());render(card());await screen.findByText('Current verified instruction');
 fireEvent.click(screen.getByRole('button',{name:'I reviewed the current feed instructions'}));
 fireEvent.click(screen.getByRole('button',{name:'Complete task'}));await waitFor(()=>expect(mockComplete).toHaveBeenCalledTimes(1));
 expect(mockComplete).toHaveBeenCalledWith(mockTask,{evidence_attachments:[]});
});
test('instruction-body touch gestures do not cause completion or skip',async()=>{
 api.get.mockResolvedValue(valid());render(card());await screen.findByText('Current verified instruction');
 const detail=screen.getByTestId('feed-instructions-task');fireEvent.touchStart(detail,{touches:[{clientX:10}]});fireEvent.touchMove(detail,{touches:[{clientX:150}]});fireEvent.touchEnd(detail);
 await act(async()=>{});expect(mockComplete).not.toHaveBeenCalled();
});
