// FF-21-R005 PR 2: on the Today page a recorded task offers Correct where the server says so, and a saved correction
// reads the day again, so the card shows what the record now says.
import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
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
import Today from './Today';

const at='2026-10-19T12:00:00Z';
const gate=(outcome,canCorrect=true)=>({id:'gate',category:'custom',title:'Check gate',status:'completed',scheduled_at:at,
  recorded_outcome:outcome,recorded:{completion_id:'c1',outcome,can_correct:canCorrect,corrected_by:'correction'}});
let day;
const todayReads=()=>api.get.mock.calls.filter(([path])=>path==='/tasks/today').length;
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();day=[gate('issue')];
  api.get.mockImplementation(path=>path==='/tasks/today'?Promise.resolve({data:{groups:{completed_today:day},counts:{}}})
    :path==='/horses'?Promise.resolve({data:[]})
    :path==='/tasks/gate/outcome-corrections'?Promise.resolve({data:{items:[],recorded:null}})
    :Promise.reject({response:{status:404}}));
  api.post.mockResolvedValue({data:{correction:{id:'k1'},task_status:'completed'}});});
const open=async()=>{
 await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});
 fireEvent.click(await screen.findByText('Recorded outcomes today'));
};

test('a recorded task offers Correct where the server says so, and a saved correction reads the day again',async()=>{
 await open();
 expect(screen.getByTestId('task-recorded-gate')).toHaveTextContent('Recorded as an issue');
 const reads=todayReads();
 day=[gate('done')];
 fireEvent.click(screen.getByTestId('correct-btn-gate'));
 fireEvent.click(screen.getByTestId('task-correct-choice-done-gate'));
 fireEvent.change(screen.getByTestId('task-correct-reason-gate'),{target:{value:'Fixed before noon'}});
 await act(async()=>{fireEvent.click(screen.getByTestId('task-correct-record-gate'));});
 expect(api.post).toHaveBeenCalledTimes(1);
 await waitFor(()=>expect(todayReads()).toBeGreaterThan(reads));
 await waitFor(()=>expect(screen.getByTestId('task-recorded-gate')).toHaveTextContent('Recorded complete'));
});

test('where the server says no, the page offers no correction',async()=>{
 day=[gate('issue',false)];
 await open();
 expect(screen.getByTestId('task-recorded-gate')).toBeInTheDocument();
 expect(screen.queryByTestId('correct-btn-gate')).toBeNull();
});
