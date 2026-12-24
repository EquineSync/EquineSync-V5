import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>({__esModule:true,default:()=>null,restrictionText:()=>'no turnout'}));jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);jest.mock('../components/RehabReviewItems',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:()=>null}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {api} from '../lib/api';
import {enqueueBulkComplete} from '../lib/taskSync';
import Today from './Today';
// The founder, 24 Dec 2026 ~08:50Z, "Yes, with limits": "Rest Done" never fills a medication dose row or a task held
// by an urgent instruction change, says how many rows it will fill, and every filled row shows Done before Record All.
const at='2026-10-19T12:00:00Z';
const limits={task:{minutes:10},stall_rest:[{horse_id:'star',order_id:'sro1',version:1,restrictions:{turnout:'none'}}]};
const ALL=[{id:'muck',category:'custom',title:'Muck out Comet',status:'due',scheduled_at:at,linked_horse_ids:['comet']},
           {id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:at},
           {id:'bute',category:'medication',title:'Bute for Star',status:'due',scheduled_at:at,linked_horse_ids:['star']},
           {id:'walk',category:'rehab',title:'Walk Star',status:'due',scheduled_at:at,linked_horse_ids:['star'],current_limits:limits},
           {id:'water',category:'custom',title:'Fill troughs',status:'due',scheduled_at:at}];
let tasks;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();tasks=ALL;
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{due_now:tasks},counts:{}}})
    :path==='/horses'?Promise.resolve({data:[{id:'comet',name:'Comet'},{id:'star',name:'Star'}]})
    :path==='/care/instruction-reviews/mine'?Promise.resolve({data:{items:[{horse_id:'comet',horse_name:'Comet',version:2,urgent:true,changes:[]}]}})
    :Promise.reject({response:{status:404}}));});
const open=async()=>{
 await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});
 await screen.findByTestId('task-instruction-review-comet');
 fireEvent.click(screen.getByTestId('bulk-mode-toggle'));fireEvent.click(screen.getByTestId('group-due_now-select-all'));
};
const radio=(outcome,id)=>screen.getByTestId(`bulk-outcome-choice-${outcome}-${id}`);
const chosenFor=id=>['done','partial','skipped','refused','issue'].filter(o=>screen.queryByTestId(`bulk-outcome-choice-${o}-${id}`)?.checked);

test('Rest Done fills Done only where it may: never a medication dose row or a held horse\'s task',async()=>{
 await open();
 fireEvent.click(screen.getByTestId('bulk-rest-done'));
 expect(chosenFor('gate')).toEqual(['done']);expect(chosenFor('water')).toEqual(['done']);
 expect(chosenFor('bute')).toEqual([]);   // a dose row: doses are recorded on Medications or row by row
 expect(chosenFor('muck')).toEqual([]);   // Comet's urgent change is unreviewed: Done is held there
 expect(chosenFor('walk')).toEqual([]);   // a rehab session with limits is logged on its own
 expect(screen.getByTestId('bulk-unchosen')).toHaveTextContent('3 still need an outcome');
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
});

test('Rest Done says how many rows it will fill, and never changes a row someone chose',async()=>{
 await open();
 expect(screen.getByTestId('bulk-rest-done')).toHaveTextContent('Rest Done (2)');
 expect(screen.getByTestId('bulk-rest-done')).toHaveAccessibleName('Rest Done (2): fills 2 rows with Done');
 fireEvent.click(radio('skipped','gate'));
 fireEvent.change(screen.getByTestId('bulk-outcome-reason-gate'),{target:{value:'Gate chain missing'}});
 expect(screen.getByTestId('bulk-rest-done')).toHaveAccessibleName('Rest Done (1): fills 1 row with Done');
 fireEvent.click(screen.getByTestId('bulk-rest-done'));
 expect(chosenFor('gate')).toEqual(['skipped']);
 expect(screen.getByTestId('bulk-outcome-reason-gate')).toHaveValue('Gate chain missing');
 expect(chosenFor('water')).toEqual(['done']);
 expect(screen.queryByTestId('bulk-rest-done')).toBeNull();   // nothing left that it may fill
});

test('each filled row shows Done before Record All; Record All waits for the rest and is the only send',async()=>{
 tasks=ALL.filter(t=>['muck','gate','water'].includes(t.id));
 await open();
 fireEvent.click(screen.getByTestId('bulk-rest-done'));
 expect(radio('done','gate')).toBeChecked();expect(radio('done','water')).toBeChecked();
 expect(screen.getByTestId('bulk-complete-confirm')).toBeDisabled();   // the held row still needs its own outcome
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
 fireEvent.click(radio('skipped','muck'));
 fireEvent.change(screen.getByTestId('bulk-outcome-reason-muck'),{target:{value:'Stall is being repaired'}});
 expect(screen.getByTestId('bulk-complete-confirm')).not.toBeDisabled();
 expect(enqueueBulkComplete).not.toHaveBeenCalled();
 await act(async()=>{fireEvent.click(screen.getByTestId('bulk-complete-confirm'));});
 await waitFor(()=>expect(enqueueBulkComplete).toHaveBeenCalledTimes(1));
 expect(enqueueBulkComplete.mock.calls[0][0]).toEqual([{task_id:'muck',outcome:'skipped',reason:'Stall is being repaired'},
   {task_id:'gate',outcome:'done',reason:''},{task_id:'water',outcome:'done',reason:''}]);
});
