import React from 'react';
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react';
import ScheduleChangeProposalPanel from './ScheduleChangeProposalPanel';
import { api } from '../lib/api';
let mockUser, mockRestore, mockValue, mockPreserve, mockLocked;
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => 'barn' } }));
jest.mock('../context/InputRecoveryContext', () => ({ RecoveryStatus: () => <span>Recovery ready</span> }));
jest.mock('../hooks/useProtectedDraft', () => ({ __esModule: true, default: options => { mockRestore=options.onRestore;mockValue=options.value; return {ready:true,preserve:mockPreserve}; } }));
jest.mock('../hooks/useOperationalRecovery', () => {
  const React=require('react');
  return { useOperationalContext: () => {
    const alive=React.useRef(true);React.useEffect(()=>()=>{alive.current=false;},[]);
    return {locked:mockLocked,lock:()=>{mockLocked=true;},capture:()=>()=>alive.current,requestConfig:{headers:{'X-Active-Barn':'barn'}}};
  }};
});
const lesson={id:'lesson',start_time:'2026-11-02T10:00:00Z'};
const root='/lesson-change-proposals';
const selection={job_id:'job',lesson_id:'lesson',candidate_index:0,proposed_date:'2026-11-02',proposed_time:'11:15',duration_min:30,arena_name:'Indoor',reason:'Review proposed time.'};
const context={selection,context_version:'c'.repeat(64),output_version:'a'.repeat(64),lesson,
  blockers:['scheduling_agreement_required','guardian_agreement_required','arena_agreement_required'],effect:'pending_scheduling_agreement_only'};
const receipt=body=>({id:'proposal',request_id:body.request_id,lesson_id:'lesson',state:'held_for_agreement',messages_sent:false,calendar_changed:false,reviewed_context:context});
function deferred(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};}
function mount(){return render(<ScheduleChangeProposalPanel lessons={[lesson]} />);}
// Fills the review and asks for the current source and agreements; fill also waits for the answer.
async function ask(overrides={}){
  fireEvent.click(screen.getByText('Open schedule proposal review'));
  fireEvent.click(screen.getByText('Load sources and retained proposals'));
  await screen.findByText('Schedule extraction 1');
  const fields={'Schedule extraction':'job','Source candidate':'0','Current lesson':'lesson','Proposed local date':'2026-11-02','Proposed arena local time':'11:15','Duration in minutes':'30','Arena name':'Indoor','Reviewed reason':'Review proposed time.',...overrides};
  for(const [label,value] of Object.entries(fields)) fireEvent.change(screen.getByLabelText(label),{target:{value}});
  fireEvent.click(screen.getByText('Check current source and agreements'));
}
async function fill(overrides={}){await ask(overrides);await screen.findByText('Current agreement requirements');}
async function approve(){await fill();fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(screen.getByText('Confirm reviewed proposal for agreement'));}
beforeEach(()=>{
 mockUser={id:'trainer',barn_id:'barn',role:'trainer'};mockLocked=false;mockPreserve=jest.fn().mockResolvedValue(true);jest.clearAllMocks();
 api.get.mockImplementation(path=>Promise.resolve({data:path===root+'/sources'?{jobs:[{id:'job',candidates:[{date:'2026-11-02',start_time:'11:00'}]}]}:{proposals:[]}}));
 api.post.mockImplementation((path,body)=>Promise.resolve({data:path.endsWith('/context')?context:receipt(body)}));
});

test('normal review shows actual holds, creates only the proposal, and preserves before dispatch',async()=>{
 mount();await fill();expect(screen.getByText('Confirm reviewed proposal for agreement')).toBeDisabled();
 expect(screen.getByText(/guardian readiness/)).toBeInTheDocument();expect(screen.getByText(/arena time conflicts/)).toBeInTheDocument();
 expect(screen.getByText(/No mail or SMS is sent here/)).toBeInTheDocument();
 fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(screen.getByText('Confirm reviewed proposal for agreement'));
 await screen.findByText(/Reviewed proposal retained for scheduling agreement/);
 expect(api.post.mock.calls.map(([path])=>path)).toEqual([root+'/context',root+'/confirm']);
 expect(mockPreserve.mock.calls[0][0].pendingConfirmation.body.context_version).toBe(context.context_version);
 expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[1]);
 expect(screen.getByText(/ordinary lesson Reschedule action only after/)).toBeInTheDocument();
});

test('editing after context review invalidates human confirmation',async()=>{
 mount();await fill();fireEvent.click(screen.getByRole('checkbox'));
 fireEvent.change(screen.getByLabelText('Reviewed reason'),{target:{value:'New reason'}});
 expect(screen.queryByText('Confirm reviewed proposal for agreement')).not.toBeInTheDocument();
 expect(api.post.mock.calls.filter(([p])=>p.endsWith('/confirm'))).toHaveLength(0);
});

test('server-normalized arena and reason permit confirmation while raw private input is retained',async()=>{
 const rawReason='  Review proposed time.\n',rawArena=' Indoor ';
 mount();await fill({'Arena name':rawArena,'Reviewed reason':rawReason});
 expect(api.post.mock.calls[0][1]).toEqual(selection);
 expect(screen.getByLabelText('Reviewed reason')).toHaveValue(rawReason);
 expect(screen.getByLabelText('Arena name')).toHaveValue(rawArena);
 fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(screen.getByText('Confirm reviewed proposal for agreement'));
 await screen.findByText(/Reviewed proposal retained for scheduling agreement/);
 const body=api.post.mock.calls.find(([p])=>p.endsWith('/confirm'))[1];
 expect(body.reason).toBe(selection.reason);expect(body.arena_name).toBe(selection.arena_name);
 expect(mockPreserve.mock.calls[0][0].form).toMatchObject({reason:rawReason,arena_name:rawArena});
 expect(mockPreserve.mock.calls[0][0].pendingConfirmation.body).toEqual(body);
 expect(mockValue.form).toMatchObject({reason:rawReason,arena_name:rawArena});
});

test('lost response retains exact request and receipt check does not repeat POST',async()=>{
 api.post.mockImplementation((path)=>path.endsWith('/context')?Promise.resolve({data:context}):Promise.reject(new Error('lost')));
 mount();await approve();await screen.findByText(/original result is unresolved/);
 const pending=mockValue.pendingConfirmation.body;
 expect(screen.getByLabelText('Reviewed reason')).toBeDisabled();
 api.get.mockResolvedValue({data:receipt(pending)});
 fireEvent.click(screen.getByText('Check original proposal receipt'));
 await screen.findByText(/Reviewed proposal retained/);
 expect(api.get).toHaveBeenLastCalledWith(root+'/receipts/'+pending.request_id,expect.any(Object));
 expect(api.post.mock.calls.filter(([p])=>p.endsWith('/confirm'))).toHaveLength(1);
});

test('missing receipt retains request without replacement or reset',async()=>{
 api.post.mockImplementation((p)=>p.endsWith('/context')?Promise.resolve({data:context}):Promise.reject(new Error('lost')));
 mount();await approve();await screen.findByText(/original result is unresolved/);const pending=mockValue.pendingConfirmation;
 api.get.mockRejectedValue({response:{status:404}});fireEvent.click(screen.getByText('Check original proposal receipt'));
 await waitFor(()=>expect(screen.getByText('Check original proposal receipt')).not.toBeDisabled());
 expect(mockValue.pendingConfirmation).toEqual(pending);expect(api.post.mock.calls.filter(([p])=>p.endsWith('/confirm'))).toHaveLength(1);
});

test('restoration keeps raw fields and original pending identity but never confirmation',async()=>{
 mount();fireEvent.click(screen.getByText('Open schedule proposal review'));
 const pending={body:{...selection,request_id:'original-id',context_version:context.context_version,expected_output_version:context.output_version,confirm_review:true}};
 act(()=>mockRestore({form:Object.fromEntries(Object.entries(selection).map(([k,v])=>[k,String(v)])),pendingConfirmation:pending}));
 expect(screen.getByLabelText('Reviewed reason')).toHaveValue(selection.reason);
 expect(screen.getByText('Check original proposal receipt')).toBeInTheDocument();
 expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});

test('late source response cannot cross an actor context change',async()=>{
 const pending=deferred();api.get.mockReturnValue(pending.promise);
 const rendered=mount();fireEvent.click(screen.getByText('Open schedule proposal review'));fireEvent.click(screen.getByText('Load sources and retained proposals'));
 mockUser={...mockUser,id:'other'};rendered.rerender(<ScheduleChangeProposalPanel lessons={[lesson]} />);
 await act(async()=>pending.resolve({data:{jobs:[{id:'secret',candidates:[]}]}}));
 expect(screen.queryByText('Schedule extraction 1')).not.toBeInTheDocument();expect(api.get).toHaveBeenCalledTimes(1);
});

test('unmount during context request produces no confirmation or preserve',async()=>{
 const pending=deferred();api.post.mockReturnValue(pending.promise);
 // Only asks: the answer's text can't appear once the panel is gone, so waiting for it would only wait out the limit.
 const rendered=mount();await ask();
 await waitFor(()=>expect(api.post).toHaveBeenCalled());rendered.unmount();
 await act(async()=>pending.resolve({data:context}));
 expect(mockPreserve).not.toHaveBeenCalled();expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(['horse_owner','parent','groom','working_student','barn_owner'])('denied %s has no panel or request',role=>{
 mockUser={...mockUser,role};mount();expect(screen.queryByText('Open schedule proposal review')).not.toBeInTheDocument();expect(api.get).not.toHaveBeenCalled();
});

test('repeated confirm click is fenced while preserving original body',async()=>{
 const pending=deferred();api.post.mockImplementation(p=>p.endsWith('/context')?Promise.resolve({data:context}):pending.promise);
 mount();await fill();fireEvent.click(screen.getByRole('checkbox'));const button=screen.getByText('Confirm reviewed proposal for agreement');fireEvent.click(button);fireEvent.click(button);
 await waitFor(()=>expect(api.post.mock.calls.filter(([p])=>p.endsWith('/confirm'))).toHaveLength(1));
 const body=api.post.mock.calls.find(([p])=>p.endsWith('/confirm'))[1];await act(async()=>pending.resolve({data:receipt(body)}));
});

test('wrong or applied receipt cannot clear original pending request',async()=>{
 api.post.mockImplementation((p,b)=>Promise.resolve({data:p.endsWith('/context')?context:{...receipt(b),calendar_changed:true}}));
 mount();await approve();await screen.findByText(/original result is unresolved/);expect(mockValue.pendingConfirmation).not.toBeNull();
});


test('definite terminal source rejection clears only pending identity and requires new review',async()=>{
 api.post.mockImplementation((p,b)=>Promise.resolve({data:p.endsWith('/context')?context:{...receipt(b),state:'rejected',reviewed_context:{...context,blockers:['current_review_required']}}}));
 mount();await approve();await screen.findByText(/original proposal was rejected before/);
 expect(mockValue.pendingConfirmation).toBeNull();expect(mockValue.form.reason).toBe(selection.reason);
 expect(screen.queryByText('Confirm reviewed proposal for agreement')).not.toBeInTheDocument();
 expect(api.post.mock.calls.filter(([p])=>p.endsWith('/confirm'))).toHaveLength(1);
});

test('recorded participant conflicts and unknown availability are named, never shown as clear',async()=>{
 const participants={subjects:{trainer:{state:'recorded_conflict',conflict_count:1},horse:{state:'not_applicable'},rider:{state:'unknown'}},personal_availability:'not_recorded'};
 api.post.mockImplementation((path,body)=>Promise.resolve({data:path.endsWith('/context')?{...context,participants,
   blockers:['scheduling_agreement_required','participant_conflict_review_required','participant_availability_unknown']}:receipt(body)}));
 mount();await fill();
 expect(screen.getByText(/already has a recorded lesson or session at this time/)).toBeInTheDocument();
 expect(screen.getByText(/availability is unknown, not clear/)).toBeInTheDocument();
 expect(screen.queryByText(/no recorded conflict/)).not.toBeInTheDocument();
 expect(screen.getByText(/trainer: recorded conflict; horse: not applicable; rider: unknown/)).toBeInTheDocument();
 expect(screen.getByText(/Personal availability is not recorded/)).toBeInTheDocument();
});

test('a context without participant results shows no participant summary',async()=>{
 mount();await fill();
 expect(screen.queryByText(/Recorded schedules/)).not.toBeInTheDocument();
 expect(screen.getByText(/arena time conflicts/)).toBeInTheDocument();
});

// FF-38-R007 (T4): apply and other times, for the lesson's own trainer.
const heldRow={id:'proposal',request_id:'r1',lesson_id:'lesson',state:'held_for_agreement',reviewed_context:context};
const applyView={proposal_id:'proposal',state:'held_for_agreement',context_version:'d'.repeat(64),selection,lesson,blockers:[],can_apply:true,arena_booking_moved:false};
function withHistory(extra={}){
 api.get.mockImplementation(path=>{
  if(path===root+'/sources')return Promise.resolve({data:{jobs:[{id:'job',candidates:[{date:'2026-11-02',start_time:'11:00'}]}]}});
  if(path===root)return Promise.resolve({data:{proposals:[heldRow]}});
  if(extra[path])return extra[path]();
  return Promise.reject({response:{status:404}});
 });
}
async function openHistory(){mount();fireEvent.click(screen.getByText('Open schedule proposal review'));fireEvent.click(screen.getByText('Load sources and retained proposals'));await screen.findByText('Check before applying');}

test('the trainer applies a held proposal once, after checking, with one confirmation',async()=>{
 withHistory({[root+'/proposal/apply']:()=>Promise.resolve({data:applyView})});
 api.post.mockResolvedValue({data:{proposal:{...heldRow,state:'applied'},lesson:{id:'lesson',start_time:'2026-11-02T11:15:00+00:00'},arena_booking_moved:false,messages_sent:false}});
 await openHistory();fireEvent.click(screen.getByText('Check before applying'));
 await screen.findByText(/There is no override/);expect(screen.getByText('Apply change')).toBeDisabled();
 fireEvent.click(screen.getByLabelText(/I teach this lesson/));fireEvent.click(screen.getByText('Apply change'));
 await screen.findByText(/Lesson moved to 2026-11-02T11:15/);
 expect(api.post).toHaveBeenCalledTimes(1);
 expect(api.post).toHaveBeenCalledWith(root+'/proposal/apply',{context_version:applyView.context_version,confirm_apply:true},expect.any(Object));
 expect(screen.getByText(/Applied by the lesson's trainer/)).toBeInTheDocument();
});

test('a conflict found while applying is named and nothing is retried',async()=>{
 withHistory({[root+'/proposal/apply']:()=>Promise.resolve({data:applyView})});
 api.post.mockRejectedValue({response:{status:409,data:{detail:{code:'schedule_conflict_review_required',blockers:['guardian_agreement_required']}}}});
 await openHistory();fireEvent.click(screen.getByText('Check before applying'));await screen.findByText(/There is no override/);
 fireEvent.click(screen.getByLabelText(/I teach this lesson/));fireEvent.click(screen.getByText('Apply change'));
 await screen.findByText(/Not applied. The lesson is unchanged/);
 expect(within(screen.getByLabelText('Apply this proposal')).getByText(/guardian readiness/)).toBeInTheDocument();
 expect(screen.queryByText('Apply change')).not.toBeInTheDocument();expect(api.post).toHaveBeenCalledTimes(1);
});

test('a blocked proposal offers no apply button',async()=>{
 withHistory({[root+'/proposal/apply']:()=>Promise.resolve({data:{...applyView,blockers:['arena_agreement_required'],can_apply:false}})});
 await openHistory();fireEvent.click(screen.getByText('Check before applying'));
 await screen.findByText(/cannot be applied while/);expect(screen.queryByText('Apply change')).not.toBeInTheDocument();
});

test('a proposal the lease refuses says the lease is why',async()=>{
 withHistory({[root+'/proposal/apply']:()=>Promise.resolve({data:{...applyView,blockers:['rider_not_allowed_by_lease'],can_apply:false}})});
 await openHistory();fireEvent.click(screen.getByText('Check before applying'));
 await screen.findByText(/lease does not allow this rider in lessons/);expect(screen.queryByText('Apply change')).not.toBeInTheDocument();
});

test('with the switch off the trainer is told to use Reschedule',async()=>{
 withHistory();await openHistory();fireEvent.click(screen.getByText('Check before applying'));
 await screen.findByText(/Applying from here is not available/);expect(api.post).not.toHaveBeenCalled();
});

test('another clear time fills the form for a fresh review and nothing is sent',async()=>{
 const other={...selection,proposed_date:'2026-11-04',proposed_time:'15:00'};
 withHistory({[root+'/proposal/options']:()=>Promise.resolve({data:{proposal_id:'proposal',options:[{opening_id:'o',selection:other,start_time:'2026-11-04T15:00:00+00:00'}],
   message_suggestion:'Could we move the lesson to one of these times?',communications:{send_allowed:false},calendar_changed:false}})});
 await openHistory();fireEvent.click(screen.getByText('Find other clear times'));
 await screen.findByText('Use this time');expect(screen.getByLabelText(/nothing is sent here/)).toHaveValue('Could we move the lesson to one of these times?');
 fireEvent.click(screen.getByText('Use this time'));
 expect(screen.getByLabelText('Proposed local date')).toHaveValue('2026-11-04');expect(screen.getByLabelText('Proposed arena local time')).toHaveValue('15:00');
 expect(api.post).not.toHaveBeenCalled();
});

test('managers see held proposals without apply controls',async()=>{
 mockUser={...mockUser,role:'barn_manager'};withHistory();mount();
 fireEvent.click(screen.getByText('Open schedule proposal review'));fireEvent.click(screen.getByText('Load sources and retained proposals'));
 await screen.findByText(/Held for agreement/);expect(screen.queryByText('Check before applying')).not.toBeInTheDocument();
});

test('an already-applied proposal reports so and refreshes the lessons', async () => {
 const refresh = jest.fn();
 withHistory({[root+'/proposal/apply']:()=>Promise.resolve({data:{proposal_id:'proposal',state:'applied',applied_start_time:'x',blockers:[],can_apply:false,arena_booking_moved:false}})});
 render(<ScheduleChangeProposalPanel lessons={[lesson]} onLessonsChanged={refresh} />);
 fireEvent.click(screen.getByText('Open schedule proposal review'));fireEvent.click(screen.getByText('Load sources and retained proposals'));
 fireEvent.click(await screen.findByText('Check before applying'));
 await screen.findByText(/already applied/);expect(refresh).toHaveBeenCalled();
 expect(screen.getByText(/Applied by the lesson's trainer/)).toBeInTheDocument();
 expect(screen.queryByText(/ordinary lesson Reschedule action only after/)).not.toBeInTheDocument();
});

test('a refusal that is not a conflict never claims the lesson is unchanged', async () => {
 withHistory({[root+'/proposal/apply']:()=>Promise.resolve({data:applyView})});
 api.post.mockRejectedValue({response:{status:409,data:{detail:{code:'schedule_change_unavailable',message:'This proposal was already applied.'}}}});
 await openHistory();fireEvent.click(screen.getByText('Check before applying'));await screen.findByText(/There is no override/);
 fireEvent.click(screen.getByLabelText(/I teach this lesson/));fireEvent.click(screen.getByText('Apply change'));
 await screen.findByText(/Check it again before applying/);expect(screen.queryByText(/lesson is unchanged/)).not.toBeInTheDocument();
});
