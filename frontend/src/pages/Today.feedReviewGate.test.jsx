import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:()=>()=>{}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>()=>null);jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {enqueueComplete,enqueueBulkComplete} from '../lib/taskSync';
import Today from './Today';
const tasks=[{id:'feed',template_id:'template',category:'feed',title:'Morning feed',status:'due',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['horse'],payload:{instructions:'Scheduled snapshot'}},{id:'custom',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-10-19T12:00:00Z'}];
const valid={data:{horse_id:'horse',meals:[{feed_template_id:'meal',task_template_id:'template',meal:'morning',time:'07:00',ration:'Recorded ration',instructions:'Current instruction',on_schedule:true}]}};
let feedRead;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();feedRead=()=>Promise.reject({response:{status:404}});api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{}}}):path==='/horses'?Promise.resolve({data:[{id:'horse',name:'Juniper'}]}):feedRead());});
test('selected unreviewed feed keeps bulk confirmation disabled; current successful review permits exactly one unchanged bulk handoff',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });await screen.findByRole('alert');fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 ['feed','custom'].forEach(id=>fireEvent.click(screen.getByTestId(`bulk-outcome-choice-done-${id}`)));
 const confirm=screen.getByTestId('bulk-complete-confirm');expect(confirm).toBeDisabled();fireEvent.click(confirm);expect(enqueueBulkComplete).not.toHaveBeenCalled();
 feedRead=()=>Promise.resolve(valid);fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));await screen.findByText('Current instruction');expect(confirm).toBeDisabled();
 fireEvent.click(screen.getByRole('button',{name:'I reviewed the current feed instructions'}));expect(confirm).toBeEnabled();
 let pending;feedRead=()=>new Promise(resolve=>{pending=resolve;});fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));expect(confirm).toBeDisabled();fireEvent.click(confirm);expect(enqueueBulkComplete).not.toHaveBeenCalled();
 await act(async()=>pending(valid));expect(confirm).toBeDisabled();fireEvent.click(screen.getByRole('button',{name:'I reviewed the current feed instructions'}));fireEvent.click(confirm);
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));expect(enqueueBulkComplete).toHaveBeenCalledWith([{task_id:'feed',outcome:'done',reason:''},{task_id:'custom',outcome:'done',reason:''}],{shared_note:'Recorded in bulk on Today',turnout_task_ids:[]});
});
test('FF-21-R005: Record All waits for every selected row to have an outcome, and a feed not given needs no review',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });await screen.findByRole('alert');fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
 const confirm=screen.getByTestId('bulk-complete-confirm');expect(confirm).toHaveTextContent('Record All');expect(confirm).toBeDisabled();
 expect(screen.getByTestId('bulk-unchosen')).toHaveTextContent('2 still need an outcome');
 // Nothing is preset: no row starts at Done (C5).
 ['feed','custom'].forEach(id=>expect(screen.getByTestId(`bulk-outcome-choice-done-${id}`)).not.toBeChecked());
 fireEvent.click(screen.getByTestId('bulk-outcome-choice-done-custom'));expect(screen.getByTestId('bulk-unchosen')).toHaveTextContent('1 still needs an outcome');
 fireEvent.click(screen.getByTestId('bulk-outcome-choice-skipped-feed'));expect(confirm).toBeDisabled();
 fireEvent.change(screen.getByTestId('bulk-outcome-reason-feed'),{target:{value:'   '}});expect(confirm).toBeDisabled();
 fireEvent.change(screen.getByTestId('bulk-outcome-reason-feed'),{target:{value:' Out on a ride '}});
 expect(screen.queryByTestId('bulk-unchosen')).not.toBeInTheDocument();expect(confirm).toBeEnabled();fireEvent.click(confirm);
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));
 expect(enqueueBulkComplete).toHaveBeenCalledWith([{task_id:'feed',outcome:'skipped',reason:'Out on a ride'},{task_id:'custom',outcome:'done',reason:''}],{shared_note:'Recorded in bulk on Today',turnout_task_ids:[]});
});
test('a held feed does not block an unrelated nonfeed completion',async()=>{
 await act(async () => { render(<MemoryRouter><Today/></MemoryRouter>); });await screen.findByRole('alert');expect(screen.getByTestId('complete-btn-feed')).toBeDisabled();
 fireEvent.click(screen.getByTestId('complete-btn-custom'));await waitFor(()=>expect(enqueueComplete).toHaveBeenCalledWith('custom',{outcome:'done',evidence_attachments:[]}));
});
