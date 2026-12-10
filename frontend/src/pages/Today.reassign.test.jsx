// FF-21-R003, the lead's ruling C (B22): "no screen may offer a task move that the server would perform ungoverned."
// Today offers Reassign only while its own read (GET /tasks/today) says care_reassignment_enabled is true, only to the
// roles POST /tasks/{id}/reassign allows (core/barn_scope.BARN_LEAD_ROLES), and only on open tasks. The move needs a
// reason, names the person it expects the task to have now, and carries one client_reassign_id per attempt. Apart from
// a 401, which asks the lead to sign in again, a refusal whose detail is a string or {code, message} is shown as the
// server words it (core/care_task_reassignment.py, and the lead check's 403 from core/barn_scope.py); a list-shaped
// 422 gets the page's own line, and a 409 reads the board again.
import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
let mockUser={id:'lead',role:'barn_manager',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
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

const LEADS=['admin','barn_owner','barn_manager','trainer'];
const open={id:'hay',category:'feed',title:'Morning hay',status:'due',scheduled_at:'2026-12-09T12:00:00Z',assignee_user_id:'groom-1',assignee_role:null};
const unassigned={id:'gate',category:'custom',title:'Check gate',status:'due',scheduled_at:'2026-12-09T12:00:00Z'};
const done={id:'stalls',category:'stall_clean',title:'Muck stalls',status:'completed',scheduled_at:'2026-12-09T08:00:00Z'};
const STAFF={items:[{id:'groom-1',full_name:'Gale Groom',role:'groom'},{id:'groom-2',full_name:'Gina Groom',role:'groom'}]};
let switchField; let todayReads; let staffAnswer; let hayAssignee; let hayGroup; let todayAnswer;
// The board: hay (with hayAssignee) in hayGroup, the gate in due_now, the stalls done.
const day=()=>{
  const groups={due_now:[unassigned],completed_today:[done]};
  groups[hayGroup]=[{...open,assignee_user_id:hayAssignee},...(groups[hayGroup]||[])];
  return {groups,counts:{},timezone:'America/New_York',...(switchField===undefined?{}:{care_reassignment_enabled:switchField})};
};
beforeEach(()=>{jest.clearAllMocks();sessionStorage.clear();
  mockUser={id:'lead',role:'barn_manager',barn_id:'barn'};switchField=true;todayReads=0;hayAssignee='groom-1';hayGroup='due_now';
  staffAnswer=()=>Promise.resolve({data:STAFF});todayAnswer=()=>Promise.resolve({data:day()});
  api.get.mockImplementation(path=>{
    if(path==='/tasks/today'){todayReads+=1;return todayAnswer();}
    if(path==='/horses')return Promise.resolve({data:[]});
    if(path==='/staff-portal/staff-directory')return staffAnswer();
    return Promise.reject({response:{status:404}});
  });
});
const show=async()=>{await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});await screen.findByTestId('complete-btn-hay');};
const openForm=async(id='hay')=>{await act(async()=>{fireEvent.click(screen.getByTestId(`reassign-${id}-open`));});};
const fill=(id,target,reason)=>{
  if(target!==undefined)fireEvent.change(screen.getByTestId(`reassign-${id}-target`),{target:{value:target}});
  if(reason!==undefined)fireEvent.change(screen.getByTestId(`reassign-${id}-reason`),{target:{value:reason}});
};
const send=async(id='hay')=>{await act(async()=>{fireEvent.click(screen.getByTestId(`reassign-${id}-send`));});};
const refuse=(status,detail)=>Promise.reject({response:{status,data:{detail}}});
afterEach(()=>{jest.useRealTimers();});
// Today's 60-second poll (Today.jsx), under fake timers.
const poll=async()=>{await act(async()=>{jest.advanceTimersByTime(60_000);});};
// core/care_task_reassignment.py: the 409 the stale check sends, with the assignment the server read.
const STALE={code:'care_reassign_stale',message:'This task was moved since you opened it; reload it.',current:{assignee_user_id:'groom-2',assignee_role:null}};

describe('the switch decides whether Reassign is offered',()=>{
  test('switch off: the board offers no Reassign control, even to a lead',async()=>{
    switchField=false;
    await show();
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
    expect(screen.queryByText('Reassign')).not.toBeInTheDocument();
  });
  test('the field missing reads as off (production today)',async()=>{
    switchField=undefined;
    await show();
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
    expect(screen.queryByText('Reassign')).not.toBeInTheDocument();
  });
  test.each([['the string "true"','true'],['1',1],['null',null]])('a field that is not true (%s) reads as off',async(_label,value)=>{
    switchField=value;
    await show();
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
  });
  test('switch on: a lead sees Reassign on each open task and none on a closed one',async()=>{
    await show();
    expect(screen.getByTestId('reassign-hay-open')).toHaveTextContent('Reassign');
    expect(screen.getByTestId('reassign-gate-open')).toBeInTheDocument();
    expect(screen.queryByTestId('reassign-stalls-open')).not.toBeInTheDocument();
  });
  test('bulk mode hides Reassign',async()=>{
    await show();
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
  });
});

describe('who sees it',()=>{
  test.each(LEADS)('%s, a role the route allows, sees Reassign',async(role)=>{
    mockUser={id:'lead',role,barn_id:'barn'};
    await show();
    expect(screen.getByTestId('reassign-hay-open')).toBeInTheDocument();
  });
  test.each(['groom','working_student'])('%s, a role the route refuses, never sees Reassign with the switch on',async(role)=>{
    mockUser={id:'worker',role,barn_id:'barn'};
    await show();
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
    expect(screen.queryByText('Reassign')).not.toBeInTheDocument();
  });
});

describe('the form',()=>{
  test('the reason is required: an empty or blank reason sends nothing and says the server\'s own words',async()=>{
    await show();await openForm();
    fill('hay','role:groom','   ');
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('Say why this task is moving.');
    expect(api.post).not.toHaveBeenCalled();
  });
  test('a person or role must be chosen',async()=>{
    await show();await openForm();
    fill('hay',undefined,'Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('Choose a person or a staff role.');
    expect(api.post).not.toHaveBeenCalled();
  });
  test('the reason holds at most the server\'s 500 characters',async()=>{
    await show();await openForm();
    expect(screen.getByTestId('reassign-hay-reason')).toHaveAttribute('maxLength','500');
    fill('hay','role:groom','x'.repeat(501));
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('The reason must be at most 500 characters.');
    expect(api.post).not.toHaveBeenCalled();
  });
  test('the staff to choose from are the barn\'s current staff, and every staff role the server takes',async()=>{
    await show();await openForm();
    const options=Array.from(screen.getByTestId('reassign-hay-target').querySelectorAll('option')).map(o=>[o.value,o.textContent]);
    expect(options).toEqual([['','Choose a person or a staff role'],
      ['person:groom-1','Gale Groom (groom)'],['person:groom-2','Gina Groom (groom)'],
      ['role:groom','Groom'],['role:working_student','Working student'],['role:trainer','Trainer'],
      ['role:barn_manager','Barn manager'],['role:admin','Admin'],['role:barn_owner','Barn owner']]);
  });
  test('a trainer the staff list refuses (403) is told so and can still choose a staff role',async()=>{
    mockUser={id:'lead',role:'trainer',barn_id:'barn'};
    staffAnswer=()=>refuse(403,'Insufficient permissions');
    await show();await openForm();
    expect(screen.getByTestId('reassign-hay-staff-refused')).toHaveTextContent("The staff list isn't open to your role, so choose a staff role.");
    const values=Array.from(screen.getByTestId('reassign-hay-target').querySelectorAll('option')).map(o=>o.value);
    expect(values.filter(v=>v.startsWith('person:'))).toEqual([]);
    expect(values).toContain('role:groom');
  });
});

describe('the request is exactly what the server reads',()=>{
  test('to a person: the person, no role, the trimmed reason, an attempt id and the person the board showed',async()=>{
    api.post.mockResolvedValue({data:{task:{...open,assignee_user_id:'groom-2'},reassignment:{id:'trs_1',reason:'Covering the show'},replayed:false}});
    await show();await openForm();
    fill('hay','person:groom-2','  Covering the show  ');
    await send();
    expect(api.post).toHaveBeenCalledTimes(1);
    const [path,body,config]=api.post.mock.calls[0];
    expect(path).toBe('/tasks/hay/reassign');
    expect(Object.keys(body).sort()).toEqual(['assignee_role','assignee_user_id','client_reassign_id','expected_assignee_role','expected_assignee_user_id','reason']);
    expect(body).toEqual({assignee_user_id:'groom-2',assignee_role:null,reason:'Covering the show',
      client_reassign_id:expect.any(String),expected_assignee_user_id:'groom-1',expected_assignee_role:null});
    expect(body.client_reassign_id.length).toBeGreaterThan(0);
    expect(body.client_reassign_id.length).toBeLessThanOrEqual(128);
    expect(config).toEqual({_expectedUser:'lead',_expectedBarn:'barn'});
  });
  test('to a role: the role, no person, and an expected person of null for a task with none',async()=>{
    api.post.mockResolvedValue({data:{task:{},reassignment:{id:'trs_2'},replayed:false}});
    await show();await openForm('gate');
    fill('gate','role:working_student','Groom is off today');
    await send('gate');
    const [path,body]=api.post.mock.calls[0];
    expect(path).toBe('/tasks/gate/reassign');
    expect(body).toEqual({assignee_user_id:null,assignee_role:'working_student',reason:'Groom is off today',
      client_reassign_id:expect.any(String),expected_assignee_user_id:null,expected_assignee_role:null});
  });
  test('a move that lands says where it went, closes the form and reads the board again',async()=>{
    api.post.mockResolvedValue({data:{task:{},reassignment:{id:'trs_1'},replayed:false}});
    await show();await openForm();
    const reads=todayReads;
    fill('hay','person:groom-2','Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('Moved to Gina Groom (groom). Your reason is recorded with the move.');
    expect(screen.queryByTestId('reassign-hay-reason')).not.toBeInTheDocument();
    await waitFor(()=>expect(todayReads).toBe(reads+1));
  });
  test('an answer with no record is not called a recorded move',async()=>{
    api.post.mockResolvedValue({data:{task:{}}});
    await show();await openForm();
    fill('hay','role:groom','Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('The task moved, but the server did not record a reason for it.');
  });
});

describe('refusals: the server\'s words where it sends a string or {code, message}',()=>{
  test('the 422 reason-required refusal (care_reassign_reason_required) is shown',async()=>{
    api.post.mockImplementation(()=>refuse(422,{code:'care_reassign_reason_required',message:'Say why this task is moving.'}));
    await show();await openForm();
    fill('hay','role:groom','Covering');
    await send();
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('Say why this task is moving.');
  });
  // core/care_task_reassignment.py sends `current` with stale and conflict only (:180-182, :214-215).
  test.each([
    ['care_reassign_stale','This task was moved since you opened it; reload it.',true],
    ['care_reassign_conflict','This task was just moved by someone else; reload it.',true],
    ['care_reassign_busy','This task is changing; try again.',false],
    ['care_task_closed','This task is completed; it can no longer be moved.',false],
  ])('a 409 (%s) is shown, not swallowed, and the board is read again',async(code,message,withCurrent)=>{
    api.post.mockImplementation(()=>refuse(409,{code,message,...(withCurrent?{current:{assignee_user_id:'secret-person-9',assignee_role:null}}:{})}));
    await show();await openForm();
    const reads=todayReads;
    fill('hay','person:groom-2','Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent(message);
    expect(document.body).not.toHaveTextContent('secret-person-9');   // the assignment the server names is never shown
    await waitFor(()=>expect(todayReads).toBe(reads+1));
  });
  test.each([
    [422,{code:'care_reassign_not_eligible',message:'Choose a current staff member of this barn.'},'Choose a current staff member of this barn.'],
    [422,{code:'care_reassign_reason_too_long',message:'The reason must be at most 500 characters.'},'The reason must be at most 500 characters.'],
    [422,{code:'care_reassign_no_change',message:'This task is already assigned that way.'},'This task is already assigned that way.'],
    [403,'Barn management or a trainer only','Barn management or a trainer only'],
    [404,'Task not found','Task not found'],
    [422,[{loc:['body','reason'],msg:'Input should be a valid string',type:'string_type'}],'The server could not read this move. Check the choices and try again.'],
  ])('a %i refusal shows the words the form gives it',async(status,detail,words)=>{
    api.post.mockImplementation(()=>refuse(status,detail));
    await show();await openForm();
    const reads=todayReads;
    fill('hay','person:groom-2','Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent(words);
    expect(todayReads).toBe(reads);   // only a 409 reads the board again
  });
});

describe('one attempt, one id',()=>{
  test('a retry after no clear answer sends the same id; another reason or person is a new id',async()=>{
    api.post.mockImplementationOnce(()=>Promise.reject(new Error('Network Error')))
      .mockImplementationOnce(()=>Promise.reject({response:{status:502}}));
    await show();await openForm();
    fill('hay','person:groom-2','Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This move may not have gone through. Try again: the same move is sent, never a second one.');
    await send();
    const ids=()=>api.post.mock.calls.map(call=>call[1].client_reassign_id);
    expect(ids()[1]).toBe(ids()[0]);
    api.post.mockImplementationOnce(()=>Promise.reject(new Error('Network Error')));
    fill('hay',undefined,'Covering the show');
    await send();
    expect(ids()[2]).not.toBe(ids()[0]);
    api.post.mockImplementationOnce(()=>Promise.reject(new Error('Network Error')));
    fill('hay','role:groom');
    await send();
    expect(ids()[3]).not.toBe(ids()[2]);
  });
  test('after a refusal another try is a new attempt',async()=>{
    api.post.mockImplementationOnce(()=>refuse(409,STALE))
      .mockImplementationOnce(()=>Promise.resolve({data:{task:{},reassignment:{id:'trs_3'},replayed:false}}));
    await show();await openForm();
    fill('hay','person:groom-2','Covering');
    await send();
    await send();
    expect(api.post).toHaveBeenCalledTimes(2);
    const [first,second]=api.post.mock.calls.map(call=>call[1].client_reassign_id);
    expect(second).not.toBe(first);
  });
  test('a second tap while the move is out sends nothing more',async()=>{
    let answer;
    api.post.mockImplementation(()=>new Promise(resolve=>{answer=resolve;}));
    await show();await openForm();
    fill('hay','person:groom-2','Covering');
    await send();
    expect(screen.getByTestId('reassign-hay-send')).toBeDisabled();
    await send();
    expect(api.post).toHaveBeenCalledTimes(1);
    await act(async()=>{answer({data:{task:{},reassignment:{id:'trs_4'},replayed:false}});});
    expect(screen.getByTestId('reassign-hay-done')).toBeInTheDocument();
  });
});

describe('the Care notices link',()=>{
  test.each(LEADS)('%s sees the Care notices link on Today',async(role)=>{
    mockUser={id:'lead',role,barn_id:'barn'};switchField=false;
    await show();
    expect(screen.getByTestId('today-care-notices-link')).toHaveAttribute('href','/care/notices');
  });
  test.each(['groom','working_student'])('%s gets no Care notices link',async(role)=>{
    mockUser={id:'someone',role,barn_id:'barn'};
    await show();
    expect(screen.queryByTestId('today-care-notices-link')).not.toBeInTheDocument();
    expect(screen.queryByText('Care notices')).not.toBeInTheDocument();
  });
  // The /today route never mounts Today for these roles (App.js); were it reached, the server refuses them the board
  // (task_engine.today_view: barn_scope.require_barn_staff, 403 "Barn staff only"), and still no link or move shows.
  test.each(['horse_owner','parent'])('%s, refused the board, gets no Care notices link and no Reassign',async(role)=>{
    mockUser={id:'someone',role,barn_id:'barn'};
    todayAnswer=()=>refuse(403,'Barn staff only');
    await act(async()=>{render(<MemoryRouter><Today/></MemoryRouter>);});
    await waitFor(()=>expect(todayReads).toBeGreaterThan(0));
    expect(screen.queryByTestId('today-care-notices-link')).not.toBeInTheDocument();
    expect(screen.queryByText('Care notices')).not.toBeInTheDocument();
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
  });
});

describe('the move expects the person the task had when the form opened',()=>{
  test('a poll that moves the task while the form is open does not change what the move expects; the server refuses it',async()=>{
    jest.useFakeTimers();
    api.post.mockImplementation(()=>refuse(409,STALE));
    await show();await openForm();
    expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent(/^This moves it from Gale Groom\.$/);
    fill('hay','role:trainer','Covering');
    hayAssignee='groom-2';   // another lead moved it
    const reads=todayReads;
    await poll();
    expect(todayReads).toBe(reads+1);
    expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent(/^This moves it from Gale Groom\.$/);
    await send();
    expect(api.post.mock.calls[0][1].expected_assignee_user_id).toBe('groom-1');
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This task was moved since you opened it; reload it.');
    expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Covering');   // the form stays open
    expect(screen.getByTestId('reassign-hay-send')).toHaveTextContent('Try again');
  });
  test('after a 409, the board read again is shown, and only Try again sends the task as it is now',async()=>{
    api.post.mockImplementationOnce(()=>refuse(409,STALE))
      .mockImplementationOnce(()=>Promise.resolve({data:{task:{},reassignment:{id:'trs_5'},replayed:false}}));
    await show();await openForm();
    fill('hay','role:trainer','Covering');
    hayAssignee='groom-2';
    await send();
    await waitFor(()=>expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent('This moves it from Gina Groom.'));
    expect(api.post).toHaveBeenCalledTimes(1);   // the reload sends nothing
    await send();
    expect(api.post.mock.calls.map(call=>call[1].expected_assignee_user_id)).toEqual(['groom-1','groom-2']);
    expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('Moved to anyone with the trainer role.');
  });
  test('who has the task is named only where the staff list this reader sees names them',async()=>{
    hayAssignee='someone-not-listed';
    await show();await openForm();
    expect(screen.queryByTestId('reassign-hay-holder')).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('someone-not-listed');
  });
  test('a reader the staff list refuses is not told who has the task',async()=>{
    mockUser={id:'lead',role:'trainer',barn_id:'barn'};
    staffAnswer=()=>refuse(403,'Insufficient permissions');
    await show();await openForm();
    expect(screen.queryByTestId('reassign-hay-holder')).not.toBeInTheDocument();
    expect(screen.queryByText(/moves it from/)).not.toBeInTheDocument();
  });
  test('a task with no person names nobody',async()=>{
    await show();await openForm('gate');
    expect(screen.queryByTestId('reassign-gate-holder')).not.toBeInTheDocument();
  });
});

describe('a form outlives its card',()=>{
  test('the task moves to another group mid-form and keeps its choice and reason',async()=>{
    jest.useFakeTimers();
    await show();await openForm();
    fill('hay','person:groom-2','Covering the show');
    hayGroup='overdue_critical';
    await poll();
    expect(screen.getByTestId('group-overdue_critical')).toContainElement(screen.getByTestId('reassign-hay-reason'));
    expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Covering the show');
    expect(screen.getByTestId('reassign-hay-target')).toHaveValue('person:groom-2');
  });
  test('a collapsed group, a category filter and bulk mode each hide the form without losing it',async()=>{
    jest.useFakeTimers();
    await show();await openForm();
    fill('hay','role:groom','Covering');
    hayGroup='later_today';   // collapsed by default (lib/todayMeta.js)
    await poll();
    expect(screen.queryByTestId('reassign-hay-reason')).not.toBeInTheDocument();
    fireEvent.click(within(screen.getByTestId('group-later_today')).getAllByRole('button',{name:'Expand group'})[0]);
    expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Covering');
    fireEvent.click(screen.getByTestId('filter-chip-custom'));
    expect(screen.queryByTestId('reassign-hay-reason')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('filter-chip-all'));
    expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Covering');
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    expect(screen.queryByTestId('reassign-hay-reason')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    expect(screen.getByTestId('reassign-hay-reason')).toHaveValue('Covering');
  });
  test('an answer that lands while the card is hidden is kept and reads the board again',async()=>{
    let answer;
    api.post.mockImplementation(()=>new Promise(resolve=>{answer=resolve;}));
    await show();await openForm();
    fill('hay','role:groom','Covering');
    await send();
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    expect(screen.queryByTestId('reassign-hay')).not.toBeInTheDocument();
    const reads=todayReads;
    await act(async()=>{answer({data:{task:{},reassignment:{id:'trs_6'},replayed:false}});});
    await waitFor(()=>expect(todayReads).toBe(reads+1));
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('Moved to anyone with the groom role. Your reason is recorded with the move.');
  });
  test('an unclear answer while the card is hidden keeps the attempt, so the resend is the same move',async()=>{
    let fail;
    api.post.mockImplementationOnce(()=>new Promise((_resolve,reject)=>{fail=reject;}))
      .mockImplementationOnce(()=>Promise.resolve({data:{task:{},reassignment:{id:'trs_7'},replayed:true}}));
    await show();await openForm();
    fill('hay','role:groom','Covering');
    await send();
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    await act(async()=>{fail(new Error('Network Error'));});
    fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This move may not have gone through.');
    await send();
    const [first,second]=api.post.mock.calls.map(call=>call[1].client_reassign_id);
    expect(second).toBe(first);
  });
});

describe('the staff list',()=>{
  test('a failed read says so, lists only roles, and Try again reads it again',async()=>{
    staffAnswer=()=>Promise.reject({response:{status:500}});
    await show();await openForm();
    expect(screen.getByTestId('reassign-hay-staff-failed')).toHaveTextContent('The staff list could not be loaded, so only staff roles are listed. Try again');
    const people=()=>Array.from(screen.getByTestId('reassign-hay-target').querySelectorAll('option')).filter(o=>o.value.startsWith('person:'));
    expect(people()).toEqual([]);
    staffAnswer=()=>Promise.resolve({data:STAFF});
    await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-staff-retry'));});
    expect(screen.queryByTestId('reassign-hay-staff-failed')).not.toBeInTheDocument();
    expect(people().map(o=>o.textContent)).toEqual(['Gale Groom (groom)','Gina Groom (groom)']);
  });
  test('of two reads out at once, only the newest answer is listed',async()=>{
    const answers=[];
    staffAnswer=()=>new Promise(resolve=>{answers.push(resolve);});
    await show();
    await openForm('hay');await openForm('gate');
    expect(answers).toHaveLength(2);
    await act(async()=>{answers[1]({data:{items:[{id:'groom-2',full_name:'Gina Groom',role:'groom'}]}});});
    await act(async()=>{answers[0]({data:{items:[{id:'old-1',full_name:'Former Hand',role:'groom'}]}});});
    expect(screen.queryByText('Former Hand (groom)')).not.toBeInTheDocument();
    expect(within(screen.getByTestId('reassign-hay-target')).getByText('Gina Groom (groom)')).toBeInTheDocument();
  });
});

test('a move to a person says the staff role is cleared, and to a role that the person is',async()=>{
  await show();await openForm();
  fill('hay','person:groom-1');
  expect(screen.getByTestId('reassign-hay-clears')).toHaveTextContent('The task moves to this person only; its staff role is cleared.');
  fill('hay','role:groom');
  expect(screen.getByTestId('reassign-hay-clears')).toHaveTextContent('The task moves to anyone with this role; its assigned person is cleared.');
});

test('each Reassign button names its task',async()=>{
  await show();
  expect(screen.getByRole('button',{name:'Reassign Morning hay'})).toBe(screen.getByTestId('reassign-hay-open'));
  expect(screen.getByRole('button',{name:'Reassign Check gate'})).toBe(screen.getByTestId('reassign-gate-open'));
});
