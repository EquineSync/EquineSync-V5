import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
let mockTasks,mockGroups,mockQueueListener;
const mockComplete=jest.fn(),mockSkip=jest.fn();
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/engineTasks',()=>({...jest.requireActual('../lib/engineTasks'),useEngineTasksToday:()=>({tasks:mockTasks,horses:{horse:{name:'Juniper'}},loading:false,complete:mockComplete,skip:mockSkip,syncStateForTask:()=>null})}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(async()=> 'queued'),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:callback=>{mockQueueListener=callback;return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('./CareEditorStatus',()=>()=>null);
jest.mock('./CareWatch',()=>()=>null);jest.mock('./PendingWrites',()=>()=>null);jest.mock('./SyncConflictsCard',()=>()=>null);jest.mock('./ScheduleConflictsCard',()=>()=>null);jest.mock('./OperationalResources',()=>()=>null);jest.mock('./today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:({state})=><span>Sync: {state}</span>}));jest.mock('./today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {enqueueSkip} from '../lib/taskSync';
import Feed from '../pages/Feed';
import Today from '../pages/Today';
import TaskCard from './today/TaskCard';
const task=(id,status='due')=>({id,template_id:'template',category:'feed',title:'Meal '+id,status,scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['horse'],payload:{instructions:'Scheduled directions'}});
const card=t=><TaskCard task={t} horses={{horse:{name:'Juniper'}}} onComplete={mockComplete} onSkip={mockSkip} syncStateForTask={()=>null}/>;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();mockTasks=[];mockGroups={due_now:[],completed_today:[]};api.get.mockImplementation(path=>Promise.resolve({data:path==='/tasks/today'?{groups:mockGroups,counts:{}}:path==='/horses'?[{id:'horse',name:'Juniper'}]:{horse_id:'horse',meals:[]}}));});
test('all-skipped Feed tasks never count as completed or use all-complete summary success',async()=>{
 mockTasks=[task('one','skipped'),task('two','skipped')];render(<Feed/>);await screen.findAllByText('No current meals are recorded.');
 const summary=screen.getByTestId('feed-page').querySelector('.status-label');expect(summary).toHaveTextContent('0 recorded complete · 2 not completed · 2 tasks');expect(summary).not.toHaveAttribute('data-tone','success');expect(screen.queryByText('2 of 2 completed')).not.toBeInTheDocument();
 expect(screen.getAllByText('Not completed')).toHaveLength(2);
});
test('Feed mixed known statuses keep separate totals and original task identity',async()=>{
 mockTasks=[task('one','completed'),task('two','skipped'),task('three')];render(<Feed/>);await screen.findAllByText('No current meals are recorded.');
 expect(screen.getByTestId('feed-page').querySelector('.status-label')).toHaveTextContent('1 recorded complete · 1 not completed · 3 tasks');
 expect(within(screen.getByTestId('feed-row-one')).getByText('Recorded complete')).toBeInTheDocument();expect(within(screen.getByTestId('feed-row-two')).getByText('Not completed')).toBeInTheDocument();
});
test('TaskCard skipped has accessible not-completed state distinct from success and no new completion affordance',async()=>{
 render(card(task('skipped','skipped')));await screen.findByText('No current meals are recorded.');
 expect(screen.getByText('Not completed')).toBeInTheDocument();expect(screen.queryByText('Recorded complete')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'Complete task'})).not.toBeInTheDocument();
});
test('completed TaskCard uses recorded-status wording rather than inventing detailed outcome',async()=>{
 render(card(task('done','completed')));await screen.findByText('No current meals are recorded.');expect(screen.getByText('Recorded complete')).toBeInTheDocument();expect(screen.queryByText('Fully fed')).not.toBeInTheDocument();
});
test.each(['completed','skipped'])('known terminal %s retains read-only task action exclusion',async status=>{
 render(card(task('terminal',status)));await screen.findByText('No current meals are recorded.');expect(screen.queryByRole('button',{name:'Complete task'})).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'Other outcome'})).not.toBeInTheDocument();expect(mockComplete).not.toHaveBeenCalled();expect(mockSkip).not.toHaveBeenCalled();
});
test('Today legacy mixed bucket is recorded outcomes, not an all-completed claim',async()=>{
 mockGroups.completed_today=[task('one','completed'),task('two','skipped')];render(<MemoryRouter><Today/></MemoryRouter>);const group=await screen.findByTestId('group-completed_today');
 expect(within(group).getByRole('button',{name:/Recorded outcomes today/})).toHaveTextContent('2 records');fireEvent.click(within(group).getAllByRole('button')[0]);
 await screen.findByText('Not completed');expect(screen.getByText('Recorded complete')).toBeInTheDocument();expect(screen.queryByText('Completed today')).not.toBeInTheDocument();expect(enqueueSkip).not.toHaveBeenCalled();
});
async function confirmFeed(outcome, pendingLabel, recordedLabel) {
 const skipped = outcome === 'skipped';
 const command = { id: 'queued-one', task_id: 'one', kind: 'single', action: skipped ? 'skip' : 'complete',
   body: skipped ? { refused: false, reason: 'Horse was at the vet' } : { outcome, payload_actual: { reason: 'Bucket cracked' } } };
 await act(async () => mockQueueListener([{ ...command, state: 'queued' }]));
 const pending = await screen.findByTestId('group-pending_feed');
 expect(within(pending).getByTestId('task-row-one')).toHaveTextContent(pendingLabel);
 expect(within(pending).getByText('Sync: queued')).toBeInTheDocument();
 expect(screen.queryByTestId('group-completed_today')).toBeNull();
 expect(screen.queryByTestId('task-recorded-one')).toBeNull();

 mockGroups = { due_now: [], completed_today: [{
   ...task('one', skipped ? 'skipped' : 'completed'), recorded_outcome: outcome,
   recorded: { completion_id: 'server-one', outcome, corrected_by: 'correction', can_correct: true },
 }] };
 await act(async () => mockQueueListener([{ ...command, state: 'synced' }]));
 const group = await screen.findByTestId('group-completed_today');
 fireEvent.click(within(group).getAllByRole('button')[0]);
 expect(await within(group).findByTestId('task-recorded-one')).toHaveTextContent(recordedLabel);
 expect(screen.queryByTestId('group-pending_feed')).toBeNull();
 expect(screen.queryByText('Recorded complete')).toBeNull();
}

test('Today queued feed skip preserves not-completed meaning and exactly one skip handoff with the worker\'s reason',async()=>{
 mockGroups.due_now=[task('one')];render(<MemoryRouter><Today/></MemoryRouter>);fireEvent.click(await screen.findByTestId('other-outcome-btn-one'));
 fireEvent.click(screen.getByTestId('task-outcome-choice-skipped-one'));expect(screen.getByTestId('task-outcome-record-one')).toBeDisabled();
 fireEvent.change(screen.getByTestId('task-outcome-reason-one'),{target:{value:'  Horse was at the vet  '}});fireEvent.click(screen.getByTestId('task-outcome-record-one'));
 await waitFor(()=>expect(enqueueSkip).toHaveBeenCalledTimes(1));expect(enqueueSkip).toHaveBeenCalledWith('one',{refused:false,reason:'Horse was at the vet'});
 await confirmFeed('skipped', 'Not Done awaiting confirmation', 'Not completed');
 expect(enqueueSkip).toHaveBeenCalledTimes(1);
 expect(mockComplete).not.toHaveBeenCalled();
});
test('Today: an issue recorded on a feed needs no feed review and stays provisional until acknowledged, never showing as complete',async()=>{
 const {enqueueComplete}=require('../lib/taskSync');
 mockGroups.due_now=[task('one')];render(<MemoryRouter><Today/></MemoryRouter>);fireEvent.click(await screen.findByTestId('other-outcome-btn-one'));
 fireEvent.click(screen.getByTestId('task-outcome-choice-issue-one'));fireEvent.change(screen.getByTestId('task-outcome-reason-one'),{target:{value:'Bucket cracked'}});
 fireEvent.click(screen.getByTestId('task-outcome-record-one'));
 await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledWith('one',{evidence_attachments:[],outcome:'issue',payload_actual:{reason:'Bucket cracked'}}));
 await confirmFeed('issue', 'Issue awaiting confirmation', 'Recorded as an issue');
 expect(enqueueComplete).toHaveBeenCalledTimes(1);
});
test('Feed Skip keeps existing semantic handler and does not require completion review',async()=>{
 mockTasks=[task('one')];render(<Feed/>);await screen.findByText('No current meals are recorded.');fireEvent.click(screen.getByRole('button',{name:'Skip'}));expect(mockSkip).toHaveBeenCalledTimes(1);expect(mockSkip).toHaveBeenCalledWith(mockTasks[0],{reason:'Skipped from Feed Room'});expect(mockComplete).not.toHaveBeenCalled();
});

test('empty Feed count remains factual zero and not an all-complete success',()=>{
 render(<Feed/>);const summary=screen.getByTestId('feed-page').querySelector('.status-label');expect(summary).toHaveTextContent('0 recorded complete · 0 not completed · 0 tasks');expect(summary).not.toHaveAttribute('data-tone','success');
});
test('unknown status never inflates the completed or not-completed known counts',async()=>{
 mockTasks=[task('unknown','unknown')];render(<Feed/>);await screen.findByText('No current meals are recorded.');const summary=screen.getByTestId('feed-page').querySelector('.status-label');expect(summary).toHaveTextContent('0 recorded complete · 0 not completed · 1 task');expect(summary).not.toHaveAttribute('data-tone','success');
});
