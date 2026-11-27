import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import RiderHealth from './RiderHealth';
import {api} from '../lib/api';

// FF-48-R005 PR C: one closed ride's draft (built in code from the rider's own readings, no model), the rider's
// corrections, what the device reported it may read, each reading's device confidence, and the rider's private save.
// Adults only at launch (founder L20, 2026-11-19T05:51:45Z): no guardian wording anywhere. Synthetic data only; the
// response shapes follow backend/core/rider_health.py (_project, read_readings, ride_draft, confirm_ride).
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},fmtDate:v=>v?String(v).slice(0,10):'—',fmtTime:v=>v?String(v).slice(11,16):'—',parseDate:v=>new Date(v),activeBarn:{get:()=>null}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'rider-1',role:'rider'}})}));

const TEXT={version:'rider-health-placeholder-v0',status:'placeholder_pending_legal_review',text:'PLACEHOLDER'};
const consents=(on)=>({consents:['workout','heart_rate','active_energy'].map(k=>({data_type:k,effective:on.includes(k)}))});
const T0='2026-10-26T14:00:00+00:00', T1='2026-10-26T14:20:30+00:00';
const GAP={from:'2026-10-26T14:10:00+00:00',to:'2026-10-26T14:15:00+00:00'};
const SEGS=[
  {id:'segment_0001',started_at:T0,ended_at:'2026-10-26T14:10:00+00:00',state:'complete'},
  {id:'segment_0002',started_at:'2026-10-26T14:15:00+00:00',ended_at:T1,state:'complete'}];
const BASE={id:'rhs_1',started_at:T0,ended_at:T1,state:'closed',source:{platform:'ios_healthkit',device:'apple_watch'},
  sample_counts:{heart_rate:4,active_energy:2},missing_segments:[GAP],corrections:[],confirmed_ride:null,
  corrected_since_confirmed:false,effective:{started_at:T0,ended_at:T1,segments:SEGS,missing_segments:[GAP],corrected:false},
  source_permissions:{latest:{heart_rate:{status:'granted',reported_at:T0},active_energy:{status:'denied',reported_at:T0}},reports:[]},
  proves_ride_occurred:false,training_record_id:null};
function readingsFor(session){
  return {truncated:false,collecting:{workout:true,heart_rate:true,active_energy:true},session:{...session,duration_seconds:1230,
    summary:{heart_rate:{unit:'count/min',count:4,min:90,mean:120.2,max:150},active_energy:{unit:'kcal',count:2,total:19.8}},
    segments:[
      {...SEGS[0],duration_seconds:600,readings_cut:false,readings:{
        heart_rate:[{at:'2026-10-26T14:01:00+00:00',value:110,confidence:0.9},{at:'2026-10-26T14:05:00+00:00',value:150,confidence:0.6},{at:'2026-10-26T14:09:00+00:00',value:131,confidence:null}]},
       summary:{heart_rate:{min:110,mean:130.3,max:150,count:3},active_energy:{total:19.8,count:2}}},
      {...SEGS[1],duration_seconds:330,readings_cut:false,readings:{heart_rate:[{at:'2026-10-26T14:16:00+00:00',value:90}]},
       summary:{heart_rate:{min:90,mean:90,max:90,count:1}}}]}};
}
const VERSION='a'.repeat(64), NEWER='b'.repeat(64);
const field=(value,provenance={})=>({value,provenance:{session_id:'rhs_1',device:'apple_watch',basis:'observation',...provenance}});
function draftFor({version=VERSION,corrected=false}={}){
  return {draft:{session_id:'rhs_1',state:'draft',version,label:"Observation, not proof: from your own device's readings. Not a judgement about you or your ride.",
    fields:{started_at:field(T0,{corrected}),ended_at:field(T1,{corrected}),duration_seconds:field(1230,{corrected}),
      moving_seconds:field(930,{segment_ids:['segment_0001','segment_0002'],open_segments:0}),pauses:field(1),missing_segments:field([GAP]),
      heart_rate:field({unit:'count/min',count:4,min:90,mean:120.2,max:150},{readings:4}),
      active_energy:field({unit:'kcal',count:2,total:19.8},{readings:2})},
    corrections_applied:corrected?1:0,source_permissions:BASE.source_permissions.latest,basis:'observation',
    proves_ride_occurred:false,model_used:false,training_record_id:null}};
}

let state;
function routes({session=BASE,on=['workout','heart_rate','active_energy'],collecting,draft,draftFail=null}={}){
  state={session,draft:draft||draftFor(),draftFail};
  api.get.mockImplementation((url)=>{
    if(url==='/rider-health/consent-text') return Promise.resolve({data:TEXT});
    if(url==='/rider-health/consents') return Promise.resolve({data:consents(on)});
    if(url==='/rider-health/sessions') return Promise.resolve({data:{sessions:[state.session]}});
    if(url==='/rider-health/sessions/rhs_1/readings'){
      const r=readingsFor(state.session);
      return Promise.resolve({data:collecting?{...r,collecting}:r});
    }
    if(url==='/rider-health/sessions/rhs_1/ride-draft'){
      if(state.draftFail) return Promise.reject({response:{status:state.draftFail}});
      return Promise.resolve({data:state.draft});
    }
    return Promise.reject(new Error('unexpected '+url));
  });
}
const calls=(path)=>api.get.mock.calls.filter(([u])=>u===path).length;
async function openRide(){
  render(<MemoryRouter><RiderHealth/></MemoryRouter>);
  fireEvent.click(within(await screen.findByTestId('rider-health-rides')).getByRole('button'));
  return screen.findByTestId('rider-health-ride');
}
const refused=(status,code)=>({response:{status,data:{detail:{code,message:'server words'}}}});
// What a datetime-local input shows for an instant, in whatever time zone the tests run in.
const local=(iso)=>{const d=new Date(iso);const p=n=>String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;};
beforeEach(()=>{jest.clearAllMocks();});

test('a closed ride shows its draft: times, moving time, pauses, summaries with their source, and the observation label',async()=>{
  routes();
  await openRide();
  const draft=await screen.findByTestId('rider-health-draft');
  expect(draft).toHaveTextContent("Observation, not proof: from your own device's readings. Not a judgement about you or your ride.");
  expect(draft).toHaveTextContent('Start: 14:00');
  expect(draft).toHaveTextContent('End: 14:20');
  expect(draft).toHaveTextContent('Length: 20 min 30 s');
  expect(draft).toHaveTextContent('Moving: 15 min 30 s');
  expect(draft).toHaveTextContent('Pauses: 1 (5 min)');
  expect(draft).not.toHaveTextContent('not recorded');   // a corrected pause isn't a gap in the device's record
  expect(draft).toHaveTextContent('Heart rate: lowest 90, average 120.2, highest 150 beats per minute, from 4 readings');
  expect(draft).toHaveTextContent('Active energy: 19.8 kcal in total, from 2 readings');
  expect(draft).toHaveTextContent('From your Apple Watch.');
  expect(draft).not.toHaveTextContent('your corrections');
  // An observation, never a judgement or a training record.
  expect(screen.queryByText(/zone|score|normal|healthy|proves|happened/i)).not.toBeInTheDocument();
  expect(screen.queryByText(/guardian|parent/i)).not.toBeInTheDocument();
});

test('a corrected draft says its times include the corrections',async()=>{
  routes({draft:draftFor({corrected:true})});
  await openRide();
  expect(await screen.findByTestId('rider-health-draft')).toHaveTextContent('These times include your corrections.');
});

test('a ride still recording has no draft and nothing to correct or save',async()=>{
  routes({session:{...BASE,state:'open',ended_at:null}});
  const ride=await openRide();
  await act(async()=>{await Promise.resolve();});
  expect(within(ride).queryByTestId('rider-health-draft')).not.toBeInTheDocument();
  expect(calls('/rider-health/sessions/rhs_1/ride-draft')).toBe(0);
  expect(within(ride).queryByRole('button',{name:/save this ride|correct the times/i})).not.toBeInTheDocument();
});

test('a draft that fails to load says so; the readings, corrections and saved ride stay',async()=>{
  routes({draftFail:500,session:{...BASE,confirmed_ride:{status:'confirmed_by_rider',confirmed_at:'2026-10-27T09:00:00+00:00',values:{},left_out:[]},
    corrections:[{id:'rhk_1',target:'session',segment_id:null,reason:'Late start',before:{started_at:T0,ended_at:T1},
      after:{started_at:'2026-10-26T14:01:00+00:00',ended_at:T1},created_at:'2026-10-27T08:00:00+00:00'}]}});
  const ride=await openRide();
  expect(await within(ride).findByText('The ride draft could not be loaded. Try again.')).toBeInTheDocument();
  expect(within(ride).getByTestId('rider-health-ride-summary')).toHaveTextContent('Heart rate: lowest 90');
  expect(within(ride).queryByRole('button',{name:/save this ride|save again/i})).not.toBeInTheDocument();
  expect(within(ride).getByTestId('rider-health-corrections')).toHaveTextContent('Late start');
  expect(within(ride).getByTestId('rider-health-saved')).toHaveTextContent('You saved this ride on 2026-10-27');
});

test('what the device reported it may read is shown per type, apart from the rider\'s own choices',async()=>{
  routes();
  const ride=await openRide();
  const perms=within(ride).getByTestId('rider-health-permissions');
  expect(perms).toHaveTextContent('What your device reported EquineSync may read');   // a report names no device
  expect(perms).toHaveTextContent('Heart rate: allowed');
  expect(perms).toHaveTextContent('Active energy: not allowed');
  expect(perms).toHaveTextContent('Ride sessions: not reported');
  expect(perms).toHaveTextContent('a setting on your device, separate from your choices above');
});

test('device confidence: a line under the summary, and the lowest per part in the table',async()=>{
  routes();
  const ride=await openRide();
  expect(within(ride).getByTestId('rider-health-confidence')).toHaveTextContent(
    '2 readings came with a confidence from your device; the lowest was 0.6.');
  fireEvent.click(within(ride).getByRole('button',{name:/show the numbers by part/i}));
  const table=within(ride).getByTestId('rider-health-ride-table');
  expect(within(table).getByText('Device confidence (lowest)')).toBeInTheDocument();
  const rows=within(table).getAllByRole('row');
  expect(rows[1]).toHaveTextContent('0.6 (2 readings)');
  expect(rows[2]).toHaveTextContent('—');
});

test('no confidence column or line when no reading came with one',async()=>{
  routes();
  const plain=readingsFor(BASE);
  plain.session.segments.forEach(s=>Object.values(s.readings).forEach(list=>list.forEach(r=>{r.confidence=null;})));
  const base=api.get.getMockImplementation();
  api.get.mockImplementation((url)=>url==='/rider-health/sessions/rhs_1/readings'?Promise.resolve({data:plain}):base(url));
  const ride=await openRide();
  expect(within(ride).queryByTestId('rider-health-confidence')).not.toBeInTheDocument();
  fireEvent.click(within(ride).getByRole('button',{name:/show the numbers by part/i}));
  expect(within(ride).queryByText('Device confidence (lowest)')).not.toBeInTheDocument();
});

test('saving sends the draft version read, says where it went, and reloads the ride',async()=>{
  routes();
  api.post.mockImplementation(()=>{
    state.session={...state.session,confirmed_ride:{status:'confirmed_by_rider',confirmed_at:'2026-10-27T09:00:00+00:00',values:{},left_out:[]}};
    return Promise.resolve({data:{confirmed_ride:state.session.confirmed_ride,label:'Saved to your rider health. Only you can see it.'}});
  });
  const ride=await openRide();
  const save=await within(ride).findByRole('button',{name:'Save this ride'});
  expect(within(ride).getByTestId('rider-health-save')).toHaveTextContent(
    'Only you can see a saved ride. It is not added to any barn, horse or training record.');
  const before=calls('/rider-health/sessions/rhs_1/readings');
  await act(async()=>{fireEvent.click(save);});
  const [url,body]=api.post.mock.calls[0];
  expect(url).toBe('/rider-health/sessions/rhs_1/ride-draft/confirm');
  expect(body.version).toBe(VERSION);
  expect(body.request_id).toMatch(/^[0-9a-f]{32}$/);
  expect(await within(ride).findByRole('status')).toHaveTextContent('Saved to your rider health. Only you can see it.');
  await waitFor(()=>expect(calls('/rider-health/sessions/rhs_1/readings')).toBeGreaterThan(before));
  expect(await within(ride).findByText(/You saved this ride on 2026-10-27, 09:00\./)).toBeInTheDocument();
  expect(within(ride).getByRole('button',{name:'Save again'})).toBeInTheDocument();
});

test('a draft that changed since it was read is not saved: the page says so and reads it again',async()=>{
  routes();
  api.post.mockRejectedValueOnce(refused(409,'rider_health_draft_changed'));
  const ride=await openRide();
  const save=await within(ride).findByRole('button',{name:'Save this ride'});
  state.draft=draftFor({version:NEWER});
  const draftsBefore=calls('/rider-health/sessions/rhs_1/ride-draft');
  await act(async()=>{fireEvent.click(save);});
  expect(await within(ride).findByRole('alert')).toHaveTextContent('The ride changed since you read it. Check it again, then save.');
  await waitFor(()=>expect(calls('/rider-health/sessions/rhs_1/ride-draft')).toBeGreaterThan(draftsBefore));
  expect(within(ride).queryByRole('status')).not.toBeInTheDocument();   // never a saved line beside the refusal
  api.post.mockResolvedValueOnce({data:{confirmed_ride:{},label:'Saved to your rider health. Only you can see it.'}});
  await act(async()=>{fireEvent.click(within(ride).getByRole('button',{name:'Save this ride'}));});
  expect(api.post.mock.calls[1][1].version).toBe(NEWER);    // the version now on screen, not the stale one
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test('a save with no answer says it may not have gone through, and its retry reuses the request id',async()=>{
  routes();
  api.post.mockRejectedValueOnce({request:{}})
    .mockResolvedValueOnce({data:{confirmed_ride:{},label:'Saved to your rider health. Only you can see it.'}});
  const ride=await openRide();
  await act(async()=>{fireEvent.click(await within(ride).findByRole('button',{name:'Save this ride'}));});
  expect(await within(ride).findByRole('alert')).toHaveTextContent(
    'No clear answer came back, so this may not have gone through. Try again: the same change is never made twice.');
  await act(async()=>{fireEvent.click(within(ride).getByRole('button',{name:'Save this ride'}));});
  const [first,second]=api.post.mock.calls.map(([,b])=>b);
  expect(second.version).toBe(first.version);
  expect(second.request_id).toBe(first.request_id);   // the same save retried: never saved twice
});

test('a saved ride says when, what was left out, and that a later correction is not in it yet',async()=>{
  routes({session:{...BASE,corrected_since_confirmed:true,
    confirmed_ride:{status:'confirmed_by_rider',confirmed_at:'2026-10-27T09:00:00+00:00',values:{},left_out:['heart_rate']}}});
  const ride=await openRide();
  const saved=await within(ride).findByTestId('rider-health-saved');
  expect(saved).toHaveTextContent('You saved this ride on 2026-10-27, 09:00. Only you can see it.');
  // left_out: types off at the save, or turned off or deleted while it was being saved (core/rider_health._finish_check).
  expect(saved).toHaveTextContent('Heart rate was left out: it was off or deleted when you saved.');
  expect(saved).toHaveTextContent('You corrected the times after saving. Save again to keep the corrected times.');
});

test('saving is refused for an account under 18 or of unknown age in plain words, with no guardian wording',async()=>{
  routes();
  api.post.mockRejectedValue(refused(403,'rider_health_guardian_consent_unavailable'));
  const ride=await openRide();
  await act(async()=>{fireEvent.click(await within(ride).findByRole('button',{name:'Save this ride'}));});
  const alert=await within(ride).findByRole('alert');
  expect(alert).toHaveTextContent('Correcting and saving rides is for adults only for now.');
  expect(alert).not.toHaveTextContent(/guardian|server words/i);
});

test('a ride deleted while saving says nothing of it is kept',async()=>{
  routes();
  api.post.mockRejectedValue(refused(410,'rider_health_session_deleted'));
  const ride=await openRide();
  await act(async()=>{fireEvent.click(await within(ride).findByRole('button',{name:'Save this ride'}));});
  expect(await within(ride).findByRole('alert')).toHaveTextContent('This ride was deleted. Nothing of it is kept.');
});

test('with ride sessions off there is nothing to correct or save, and the page says why',async()=>{
  routes({on:['heart_rate'],collecting:{workout:false,heart_rate:false,active_energy:false}});
  const ride=await openRide();
  expect(await within(ride).findByTestId('rider-health-draft')).toBeInTheDocument();
  expect(within(ride).getByText('Ride sessions are off, so rides cannot be corrected or saved now.')).toBeInTheDocument();
  expect(within(ride).queryByRole('button',{name:/save this ride|correct the times/i})).not.toBeInTheDocument();
});

test('correcting the whole ride sends the times and the reason, keeps the recorded times, and reloads',async()=>{
  routes();
  api.post.mockImplementation((url,body)=>{
    state.session={...state.session,corrections:[{id:'rhk_1',target:'session',segment_id:null,reason:body.reason,
      before:{started_at:T0,ended_at:T1},after:{started_at:body.started_at,ended_at:body.ended_at},created_at:'2026-10-27T08:00:00+00:00'}]};
    return Promise.resolve({data:{session:state.session}});
  });
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  expect(within(form).getByLabelText('What to correct')).toHaveValue('session');
  const start=within(form).getByLabelText('Start');
  const end=within(form).getByLabelText('End');
  expect(new Date(start.value).getTime()).toBe(new Date(T0).getTime());   // prefilled with the times in use
  expect(new Date(end.value).getTime()).toBe(new Date(T1).getTime());
  const saveButton=within(form).getByRole('button',{name:'Save the correction'});
  expect(saveButton).toBeDisabled();                                       // a reason is required
  fireEvent.change(start,{target:{value:local('2026-10-26T14:02:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Started the watch late'}});
  await act(async()=>{fireEvent.click(saveButton);});
  const [url,body]=api.post.mock.calls[0];
  expect(url).toBe('/rider-health/sessions/rhs_1/corrections');
  expect(body).toMatchObject({target:'session',segment_id:null,reason:'Started the watch late',
    started_at:'2026-10-26T14:02:00.000Z',ended_at:T1});   // the end was not changed: sent exactly as the server had it
  expect(body.request_id).toMatch(/^[0-9a-f]{32}$/);
  expect(await within(ride).findByRole('status')).toHaveTextContent(
    'Correction saved. The times your device recorded are kept as they were; the ride now uses yours.');
  const list=await within(ride).findByTestId('rider-health-corrections');
  expect(list).toHaveTextContent('The whole ride');
  expect(list).toHaveTextContent('Started the watch late');
  expect(list).toHaveTextContent('was 14:00 to 14:20');
});

test('correcting one part sends that part, and an end before the start is caught before sending',async()=>{
  routes();
  api.post.mockResolvedValue({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('What to correct'),{target:{value:'segment_0002'}});
  expect(new Date(within(form).getByLabelText('Start').value).getTime()).toBe(new Date(SEGS[1].started_at).getTime());
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Paused late'}});
  fireEvent.change(within(form).getByLabelText('End'),{target:{value:local('2026-10-26T13:00:00Z')}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(api.post).not.toHaveBeenCalled();
  expect(within(form).getByRole('alert')).toHaveTextContent('The end has to be after the start.');
  fireEvent.change(within(form).getByLabelText('End'),{target:{value:local('2026-10-26T14:20:00Z')}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(api.post.mock.calls[0][1]).toMatchObject({target:'segment',segment_id:'segment_0002',reason:'Paused late'});
});

test('a refused correction says why in plain words; a retry of the same correction reuses its request id',async()=>{
  routes();
  api.post.mockRejectedValueOnce(refused(422,'rider_health_correction_out_of_bounds'))
    .mockRejectedValueOnce({request:{}})   // no answer at all (network)
    .mockResolvedValueOnce({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Typo'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(within(form).getByRole('alert')).toHaveTextContent(
    'A part of the ride has to stay inside the ride and not overlap another part, and the ride has to keep every part.');
  expect(within(ride).queryByRole('status')).not.toBeInTheDocument();
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Typo fixed'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  // No answer: the write may have landed, so the page never claims nothing changed; a retry reuses the request id.
  expect(within(form).getByRole('alert')).toHaveTextContent(
    'No clear answer came back, so this may not have gone through. Try again: the same change is never made twice.');
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  const ids=api.post.mock.calls.map(([,b])=>b.request_id);
  expect(ids[1]).not.toBe(ids[0]);   // a different correction: a new request id
  expect(ids[2]).toBe(ids[1]);       // the same correction retried: the same id, so it is never applied twice
});

test('corrections of a part read by part number, with what the times were',async()=>{
  routes({session:{...BASE,corrections:[{id:'rhk_1',target:'segment',segment_id:'segment_0002',reason:'Paused late',
    before:{started_at:'2026-10-26T14:15:00+00:00',ended_at:T1},after:{started_at:'2026-10-26T14:16:00+00:00',ended_at:T1},
    created_at:'2026-10-27T08:00:00+00:00'}]}});
  const ride=await openRide();
  const list=await within(ride).findByTestId('rider-health-corrections');
  expect(list).toHaveTextContent('Part 2: 14:16 to 14:20 (was 14:15 to 14:20). Why: Paused late. Corrected 2026-10-27, 08:00.');
});

test('a correction with no answer reloads the ride, and its retry after Cancel and reopening reuses the request id',async()=>{
  routes();
  api.post.mockRejectedValueOnce({request:{}}).mockResolvedValueOnce({data:{session:BASE}});
  const ride=await openRide();
  const open=async()=>{   // the opener waits for any read-back first (it may have landed)
    const opener=await within(ride).findByRole('button',{name:'Correct the times'});
    await waitFor(()=>expect(opener).not.toBeDisabled());
    fireEvent.click(opener);
    return within(ride).getByTestId('rider-health-correct');
  };
  let form=await open();
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Typo'}});
  const readingsBefore=calls('/rider-health/sessions/rhs_1/readings');
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  await waitFor(()=>expect(calls('/rider-health/sessions/rhs_1/readings')).toBeGreaterThan(readingsBefore));   // so the rider can see if it landed
  fireEvent.click(within(form).getByRole('button',{name:'Cancel'}));
  form=await open();
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Typo'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  const [first,second]=api.post.mock.calls.map(([,b])=>b);
  expect(second).toEqual(first);   // the same correction, the same request id: never appended twice
});

test('times the rider did not change are sent exactly as stored, fractions of a second included',async()=>{
  const END='2026-10-26T14:20:30.500000+00:00';
  routes({session:{...BASE,ended_at:END,effective:{...BASE.effective,ended_at:END,
    segments:[SEGS[0],{...SEGS[1],ended_at:END}]}}});
  api.post.mockResolvedValue({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T14:01:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(api.post.mock.calls[0][1]).toMatchObject({started_at:'2026-10-26T14:01:00.000Z',ended_at:END});
});

test('opening Correct the times moves focus into the form, and the reason says it is needed',async()=>{
  routes();
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  await waitFor(()=>expect(within(form).getByLabelText('What to correct')).toHaveFocus());
  expect(within(form).getByLabelText('Why')).toHaveAccessibleDescription('A reason is needed to save a correction.');
});

test('a save or a correction reloads the rides list too, and the list shows corrected times',async()=>{
  routes();
  api.post.mockImplementation(()=>{
    state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
      effective:{...BASE.effective,started_at:'2026-10-26T14:02:00+00:00',corrected:true}};
    return Promise.resolve({data:{session:state.session}});
  });
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  const listBefore=calls('/rider-health/sessions');
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  await waitFor(()=>expect(calls('/rider-health/sessions')).toBeGreaterThan(listBefore));
  const row=within(screen.getByTestId('rider-health-rides')).getAllByRole('button')[0];
  await waitFor(()=>expect(row).toHaveTextContent('14:02'));
});

test('a save that changes the ride reads the draft again, so the next save sends the new version',async()=>{
  routes({session:{...BASE,updated_at:'2026-10-27T08:00:00+00:00'}});
  api.post.mockImplementation(()=>{
    state.session={...state.session,updated_at:'2026-10-27T09:00:00+00:00',
      confirmed_ride:{status:'confirmed_by_rider',confirmed_at:'2026-10-27T09:00:00+00:00',values:{},left_out:[]}};
    state.draft=draftFor({version:NEWER});
    return Promise.resolve({data:{confirmed_ride:state.session.confirmed_ride,label:'Saved to your rider health. Only you can see it.'}});
  });
  const ride=await openRide();
  await act(async()=>{fireEvent.click(await within(ride).findByRole('button',{name:'Save this ride'}));});
  await act(async()=>{fireEvent.click(await within(ride).findByRole('button',{name:'Save again'}));});
  expect(api.post.mock.calls[1][1].version).toBe(NEWER);
});

test('parts keep their recorded numbers in the form, even after a correction moved one before another',async()=>{
  const moved=[{...SEGS[1],started_at:'2026-10-26T14:01:00+00:00',ended_at:'2026-10-26T14:05:00+00:00'},
               {...SEGS[0],started_at:'2026-10-26T14:06:00+00:00',ended_at:'2026-10-26T14:10:00+00:00'}];   // corrected order
  routes({session:{...BASE,effective:{...BASE.effective,segments:moved,corrected:true}}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const options=within(within(ride).getByLabelText('What to correct')).getAllByRole('option');
  expect(options[1]).toHaveValue('segment_0001');
  expect(options[1]).toHaveTextContent('Part 1 (14:06 to 14:10)');
  expect(options[2]).toHaveValue('segment_0002');
});

test('a correction refused because the ride changed closes the form, says so, and reloads the ride',async()=>{
  routes();
  api.post.mockRejectedValue(refused(409,'rider_health_session_changed'));
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  const before=calls('/rider-health/sessions/rhs_1/readings');
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(within(ride).queryByTestId('rider-health-correct')).not.toBeInTheDocument();   // no form holding the old times
  expect(within(ride).getByRole('alert')).toHaveTextContent('The ride changed while you were correcting it. Check its times, then correct it again.');
  await waitFor(()=>expect(calls('/rider-health/sessions/rhs_1/readings')).toBeGreaterThan(before));
  await waitFor(()=>expect(within(ride).getByRole('alert')).toHaveFocus());   // on the refusal itself, so it is read out
});

test('Cancel puts focus back on Correct the times',async()=>{
  routes();
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  fireEvent.click(within(within(ride).getByTestId('rider-health-correct')).getByRole('button',{name:'Cancel'}));
  await waitFor(()=>expect(within(ride).getByRole('button',{name:'Correct the times'})).toHaveFocus());
});

test('a correction that landed without an answer, retried after Cancel, reuses its request id (times compared as instants)',async()=>{
  routes();
  let landed=null;
  api.post.mockImplementationOnce((url,body)=>{
    landed=body;   // the server stored it, but the answer was lost
    const after={started_at:'2026-10-26T14:02:00+00:00',ended_at:T1};   // the server's own spelling of the same instants
    state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
      corrections:[{id:'rhk_1',target:'session',segment_id:null,reason:body.reason,before:{started_at:T0,ended_at:T1},after,created_at:'2026-10-27T08:00:00+00:00'}],
      effective:{...BASE.effective,...after,corrected:true}};
    return Promise.reject({request:{}});
  }).mockResolvedValueOnce({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  let form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T14:02:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(await within(ride).findByTestId('rider-health-corrections')).toHaveTextContent('Late start');   // the reload shows it landed
  fireEvent.click(within(form).getByRole('button',{name:'Cancel'}));
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  const second=api.post.mock.calls[1][1];
  expect(second.started_at).toBe('2026-10-26T14:02:00+00:00');   // pre-filled from the landed correction, sent as stored
  expect(second.request_id).toBe(landed.request_id);           // the same change: an exact replay, never appended twice
});

test('one change reloads the ride once',async()=>{
  routes();
  api.post.mockResolvedValue({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  const base=api.get.getMockImplementation();   // the page's list answers a little later, as over a network
  api.get.mockImplementation((url)=>url==='/rider-health/sessions'?new Promise(r=>setTimeout(()=>r(base(url)),15)):base(url));
  const before=calls('/rider-health/sessions/rhs_1/readings');
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  await act(async()=>{await new Promise(r=>setTimeout(r,60));});
  expect(calls('/rider-health/sessions/rhs_1/readings')).toBe(before+1);
});

test('the ride still reloads when the page reload after a change fails',async()=>{
  routes();
  api.post.mockResolvedValue({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  const base=api.get.getMockImplementation();
  api.get.mockImplementation((url)=>url==='/rider-health/sessions'?Promise.reject({response:{status:500}}):base(url));
  const before=calls('/rider-health/sessions/rhs_1/readings');
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  await waitFor(()=>expect(calls('/rider-health/sessions/rhs_1/readings')).toBe(before+1));
});

test('a saved line stays when the draft reload after it fails',async()=>{
  routes();
  api.post.mockImplementation(()=>{
    state.session={...state.session,updated_at:'2026-10-27T09:00:00+00:00'};
    state.draftFail=500;
    return Promise.resolve({data:{confirmed_ride:{},label:'Saved to your rider health. Only you can see it.'}});
  });
  const ride=await openRide();
  await act(async()=>{fireEvent.click(await within(ride).findByRole('button',{name:'Save this ride'}));});
  expect(await within(ride).findByText('The ride draft could not be loaded. Try again.')).toBeInTheDocument();
  expect(within(ride).getByRole('status')).toHaveTextContent('Saved to your rider health. Only you can see it.');
});

test('with no Save button, a correction after saving is described without asking to save again',async()=>{
  routes({on:['heart_rate'],collecting:{workout:false,heart_rate:false,active_energy:false},session:{...BASE,corrected_since_confirmed:true,
    confirmed_ride:{status:'confirmed_by_rider',confirmed_at:'2026-10-27T09:00:00+00:00',values:{},left_out:[]}}});
  const ride=await openRide();
  const saved=await within(ride).findByTestId('rider-health-saved');
  await within(ride).findByTestId('rider-health-draft');
  expect(saved).toHaveTextContent('You corrected the times after saving. The saved ride still has the times from before.');
  expect(saved).not.toHaveTextContent('Save again');
});

test('correcting is refused for an account under 18 or of unknown age in plain words, with no guardian wording',async()=>{
  routes();
  api.post.mockRejectedValue(refused(403,'rider_health_guardian_consent_unavailable'));
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  const alert=within(form).getByRole('alert');
  expect(alert).toHaveTextContent('Correcting and saving rides is for adults only for now.');
  expect(alert).not.toHaveTextContent(/guardian|server words/i);
});

test('while the draft is still loading, a correction after saving does not read as if no Save will come',async()=>{
  routes({session:{...BASE,corrected_since_confirmed:true,
    confirmed_ride:{status:'confirmed_by_rider',confirmed_at:'2026-10-27T09:00:00+00:00',values:{},left_out:[]}}});
  const base=api.get.getMockImplementation();
  api.get.mockImplementation((url)=>url==='/rider-health/sessions/rhs_1/ride-draft'?new Promise(()=>{}):base(url));   // never answers
  const ride=await openRide();
  const saved=await within(ride).findByTestId('rider-health-saved');
  expect(within(ride).getByText('Loading the draft…')).toBeInTheDocument();
  expect(saved).not.toHaveTextContent('The saved ride still has the times from before.');
});

test('after a correction is saved, the form opens again only once the ride is read back, with the corrected times',async()=>{
  // CodeRabbit on #1629: a form reopened before the reload would pre-fill the times from before the correction.
  routes();
  let releaseReadings;
  api.post.mockImplementation((url,body)=>{
    state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
      corrections:[{id:'rhk_1',target:'session',segment_id:null,reason:body.reason,before:{started_at:T0,ended_at:T1},
        after:{started_at:body.started_at,ended_at:body.ended_at},created_at:'2026-10-27T08:00:00+00:00'}],
      effective:{...BASE.effective,started_at:body.started_at,corrected:true}};
    const base=api.get.getMockImplementation();
    api.get.mockImplementation((u)=>u==='/rider-health/sessions/rhs_1/readings'
      ?new Promise(r=>{releaseReadings=()=>{api.get.mockImplementation(base);r(base(u));};}):base(u));
    return Promise.resolve({data:{session:state.session}});
  });
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  let form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T13:59:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Started early'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  const again=within(ride).getByRole('button',{name:'Correct the times'});
  expect(again).toBeDisabled();                                  // the ride hasn't been read back yet
  await act(async()=>{releaseReadings(); await Promise.resolve();});
  await waitFor(()=>expect(within(ride).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
  fireEvent.click(within(ride).getByRole('button',{name:'Correct the times'}));
  form=within(ride).getByTestId('rider-health-correct');
  expect(new Date(within(form).getByLabelText('Start').value).getTime()).toBe(new Date('2026-10-26T13:59:00Z').getTime());
});

test('each unanswered correction keeps its own request id, whatever is tried in between',async()=>{
  // CodeRabbit on #1629: correction B must not take correction A's remembered id.
  routes();
  api.post.mockRejectedValueOnce({request:{}})                                     // A: no answer
    .mockRejectedValueOnce(refused(422,'rider_health_correction_out_of_bounds'))   // B: refused
    .mockResolvedValueOnce({data:{session:BASE}});                                 // A again
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  const why=within(form).getByLabelText('Why');
  const save=()=>act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  fireEvent.change(why,{target:{value:'Correction A'}}); await save();
  fireEvent.change(why,{target:{value:'Correction B'}}); await save();
  fireEvent.change(why,{target:{value:'Correction A'}}); await save();
  const [a,b,a2]=api.post.mock.calls.map(([,body])=>body);
  expect(b.request_id).not.toBe(a.request_id);
  expect(a2).toEqual(a);   // A again: the same request id, so it is never appended twice
});

test('a correction\'s reload overtaken by a newer one that fails still reads the ride again',async()=>{
  // CodeRabbit on #1629: an overtaken reload must not count as having refreshed the ride.
  routes();
  api.post.mockResolvedValue({data:{session:BASE}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  const base=api.get.getMockImplementation();
  let releaseFirst;
  let calls=0;
  api.get.mockImplementation((u)=>{
    if(u!=='/rider-health/sessions') return base(u);
    calls+=1;
    if(calls===1) return new Promise(r=>{releaseFirst=()=>r(base(u));});   // the correction's reload: held
    return Promise.reject({response:{status:500}});                          // the newer reload fails
  });
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  fireEvent.click(within(screen.getByTestId('rider-health-choices')).getAllByRole('button',{name:'Turn off'})[0]);
  expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  const before=calls_('/rider-health/sessions/rhs_1/readings');
  await act(async()=>{releaseFirst();});
  await waitFor(()=>expect(calls_('/rider-health/sessions/rhs_1/readings')).toBeGreaterThan(before));
});

test('a read already on its way when a retried correction is saved does not open the form again on the old times',async()=>{
  // Review at 5eec5ac3: the read started by an unanswered try can land after its retry is saved. Only a read started
  // after the save has the corrected times.
  routes();
  const base=api.get.getMockImplementation();
  let readings=0, lists=0, releaseOld, releaseList;
  api.get.mockImplementation((u)=>{
    if(u==='/rider-health/sessions/rhs_1/readings'&&++readings===2){
      const old=base(u);                                        // the ride as it was when this read started
      return new Promise(r=>{releaseOld=()=>r(old);});
    }
    if(u==='/rider-health/sessions'&&++lists===3) return new Promise(r=>{releaseList=()=>r(base(u));});   // after the save
    return base(u);
  });
  api.post.mockRejectedValueOnce({request:{}})                 // no answer, and it did not land
    .mockImplementationOnce((url,body)=>{
      state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
        effective:{...BASE.effective,started_at:body.started_at,corrected:true}};
      return Promise.resolve({data:{session:state.session}});
    });
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T13:59:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Started early'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  await waitFor(()=>expect(readings).toBe(2));                  // the unanswered try reads the ride again: held
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});   // saved
  await act(async()=>{releaseOld(); await Promise.resolve();}); // the older read lands after the save
  expect(within(ride).getByRole('button',{name:'Correct the times'})).toBeDisabled();
  await act(async()=>{releaseList(); await Promise.resolve();});
  await waitFor(()=>expect(within(ride).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
  fireEvent.click(within(ride).getByRole('button',{name:'Correct the times'}));
  const start=within(within(ride).getByTestId('rider-health-correct')).getByLabelText('Start');
  expect(new Date(start.value).getTime()).toBe(new Date('2026-10-26T13:59:00Z').getTime());
});

test('after a refusal because the ride changed, the form opens again only once the ride is read back',async()=>{
  // Review at 5eec5ac3: reopened before the reload, the form would pre-fill the times the server just called stale.
  routes();
  api.post.mockRejectedValue(refused(409,'rider_health_session_changed'));
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  const base=api.get.getMockImplementation();
  let release;
  api.get.mockImplementation((u)=>u==='/rider-health/sessions'
    ?new Promise(r=>{release=()=>{api.get.mockImplementation(base);r(base(u));};}):base(u));
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(within(ride).getByRole('button',{name:'Correct the times'})).toBeDisabled();   // not read back yet
  await act(async()=>{release(); await Promise.resolve();});
  await waitFor(()=>expect(within(ride).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
});

test('a read-back that fails after a saved correction still holds the form until a later read lands',async()=>{
  // CodeRabbit on #1629 (15:19Z): the failed read hides the draft, and the next read shows the times from before while
  // it is on its way. The form must not open on them: the server takes no baseline, so a submit would undo the save.
  routes();
  const base=api.get.getMockImplementation();
  let readings=0, release;
  api.get.mockImplementation((u)=>{
    if(u==='/rider-health/sessions/rhs_1/readings'){
      readings+=1;
      if(readings===2) return Promise.reject({response:{status:500}});            // the read-back after the save fails
      if(readings===3) return new Promise(r=>{release=()=>r(base(u));});          // the next read: held
    }
    return base(u);
  });
  api.post.mockImplementation((url,body)=>{
    if(!url.endsWith('/corrections')) return Promise.resolve({data:{}});
    state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
      effective:{...BASE.effective,started_at:body.started_at,corrected:true}};
    return Promise.resolve({data:{session:state.session}});
  });
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T13:59:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Started early'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  expect(await screen.findByText('This ride could not be loaded. Try again.')).toBeInTheDocument();
  fireEvent.click(within(screen.getByTestId('rider-health-choices')).getAllByRole('button',{name:'Turn off'})[0]);
  await waitFor(()=>expect(readings).toBe(3));
  const again=await within(await screen.findByTestId('rider-health-ride')).findByRole('button',{name:'Correct the times'});
  expect(again).toBeDisabled();                                   // the times shown are from before the correction
  await act(async()=>{release(); await Promise.resolve();});
  const shown=await screen.findByTestId('rider-health-ride');
  await waitFor(()=>expect(within(shown).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
  fireEvent.click(within(shown).getByRole('button',{name:'Correct the times'}));
  const start=within(within(shown).getByTestId('rider-health-correct')).getByLabelText('Start');
  expect(new Date(start.value).getTime()).toBe(new Date('2026-10-26T13:59:00Z').getTime());
});

test('a correction with no clear answer holds the form, after Cancel, until the ride is read back',async()=>{
  // Review at dc5cf231: it may have landed, so the times on screen may be from before it.
  routes();
  const base=api.get.getMockImplementation();
  let readings=0, release;
  api.get.mockImplementation((u)=>{
    if(u==='/rider-health/sessions/rhs_1/readings'&&++readings===2) return new Promise(r=>{release=()=>r(base(u));});
    return base(u);
  });
  api.post.mockRejectedValueOnce({request:{}});
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Late start'}});
  await act(async()=>{fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));});
  await waitFor(()=>expect(readings).toBe(2));
  fireEvent.click(within(form).getByRole('button',{name:'Cancel'}));
  expect(within(ride).getByRole('button',{name:'Correct the times'})).toBeDisabled();
  // A disabled button can't take focus, so the draft's heading does: focus is never lost (review at 76e20d29).
  await waitFor(()=>expect(document.activeElement?.id).toBe('rider-health-draft-rhs_1'));
  await act(async()=>{release(); await Promise.resolve();});
  await waitFor(()=>expect(within(ride).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
});

test('a ride opened again is read again when the reload after its correction fails',async()=>{
  // Review at 76e20d29: the read that follows a failed page reload must reach the ride on screen, not the closed one.
  routes();
  const base=api.get.getMockImplementation();
  let readings=0, lists=0, saved;
  api.get.mockImplementation((u)=>{
    if(u==='/rider-health/sessions/rhs_1/readings') readings+=1;
    if(u==='/rider-health/sessions'&&++lists===2) return Promise.reject({response:{status:500}});   // after the save
    return base(u);
  });
  api.post.mockImplementation((url,body)=>new Promise(r=>{saved=()=>{
    state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
      effective:{...BASE.effective,started_at:body.started_at,corrected:true}};
    r({data:{session:state.session}});
  };}));
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T13:59:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Started early'}});
  fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));   // on its way
  const toggle=within(screen.getByTestId('rider-health-rides')).getAllByRole('button')[0];
  fireEvent.click(toggle);
  fireEvent.click(toggle);
  await within(await screen.findByTestId('rider-health-ride')).findByRole('button',{name:'Correct the times'});
  await waitFor(()=>expect(readings).toBe(2));
  await act(async()=>{saved(); await Promise.resolve();});       // lands; the page reload after it fails
  expect(await screen.findByText('Rider health could not be loaded. Try again.')).toBeInTheDocument();
  await waitFor(()=>expect(readings).toBe(3));                   // so the ride on screen is read again itself
  const shown=await screen.findByTestId('rider-health-ride');
  await waitFor(()=>expect(within(shown).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
  fireEvent.click(within(shown).getByRole('button',{name:'Correct the times'}));
  const start=within(within(shown).getByTestId('rider-health-correct')).getByLabelText('Start');
  expect(new Date(start.value).getTime()).toBe(new Date('2026-10-26T13:59:00Z').getTime());
});

test('a correction saved after its ride was closed and opened again still holds the form until it is read back',async()=>{
  // Review at dc5cf231: the reopened ride is a new detail; the wait must reach it, by ride, from the page.
  routes();
  const base=api.get.getMockImplementation();
  let readings=0, saved, releaseRead;
  api.get.mockImplementation((u)=>{
    if(u==='/rider-health/sessions/rhs_1/readings'&&++readings===3) return new Promise(r=>{releaseRead=()=>r(base(u));});
    return base(u);
  });
  api.post.mockImplementation((url,body)=>new Promise(r=>{saved=()=>{
    state.session={...state.session,updated_at:'2026-10-27T08:00:01+00:00',
      effective:{...BASE.effective,started_at:body.started_at,corrected:true}};
    r({data:{session:state.session}});
  };}));
  const ride=await openRide();
  fireEvent.click(await within(ride).findByRole('button',{name:'Correct the times'}));
  const form=within(ride).getByTestId('rider-health-correct');
  fireEvent.change(within(form).getByLabelText('Start'),{target:{value:local('2026-10-26T13:59:00Z')}});
  fireEvent.change(within(form).getByLabelText('Why'),{target:{value:'Started early'}});
  fireEvent.click(within(form).getByRole('button',{name:'Save the correction'}));   // on its way
  const toggle=within(screen.getByTestId('rider-health-rides')).getAllByRole('button')[0];
  fireEvent.click(toggle);                                       // closed
  fireEvent.click(toggle);                                       // and opened again: a new read, from before the save
  const again=await within(await screen.findByTestId('rider-health-ride')).findByRole('button',{name:'Correct the times'});
  await waitFor(()=>expect(readings).toBe(2));
  await act(async()=>{saved(); await Promise.resolve();});       // the correction lands; its reload is read 3, held
  await waitFor(()=>expect(readings).toBe(3));
  expect(again).toBeDisabled();
  await act(async()=>{releaseRead(); await Promise.resolve();});
  const shown=await screen.findByTestId('rider-health-ride');
  await waitFor(()=>expect(within(shown).getByRole('button',{name:'Correct the times'})).not.toBeDisabled());
  fireEvent.click(within(shown).getByRole('button',{name:'Correct the times'}));
  const start=within(within(shown).getByTestId('rider-health-correct')).getByLabelText('Start');
  expect(new Date(start.value).getTime()).toBe(new Date('2026-10-26T13:59:00Z').getTime());
});
function calls_(path){return api.get.mock.calls.filter(([u])=>u===path).length;}
